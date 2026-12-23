# The wizard's API — `/api/onboarding/*`

Everything the onboarding wizard (`../minty-onboarding-web`) calls, served here byte-for-byte on the
same paths Minty's Flask still answers (`Minty/blueprints/entity/routes/create.py`; not
`payment-method`, `billing/*` or `finalize` since 2026-10-06) — the
wizard's `lib/apiRoutes.ts` decides which service gets each path. Routers:
`onboarding/api_reference.py`, `api_state.py`, `api_entity.py`, `api_pettycash.py`,
`api_invites.py`, `api_modules.py`, `api_billing.py`, `api_me.py`; services under
`onboarding/services/`. The migration groups (A–G) and the deliberate divergences from
Flask are in the repo `README.md`.

## Reference (public)

`GET /server-time` — "today" in Hong Kong, server-authoritative, so a date the wizard
defaults to never comes from the browser's clock. `GET /currencies`, `GET /countries` —
the registries Step 1 needs (`currency_info`, `country_info`), read from the database. Each
currency carries `decimal_places` (Step 5 types the opening balance in it; JPY is 0) and each
country its own `currency_id` (or null), which Step 1 preselects when the country is picked.
`GET /countries` lists only the ACTIVE countries, HK, SG, KR, AU, US first (`display_order` 1-5),
then A-Z; each row's `suggested` is true below the 999 default, and Step 1 draws a line under the
last suggested one (the user, 2026-12-11). **Not offered where GDPR or a GDPR-like law applies** (the user, 2026-12-09): the EU 27, Iceland, Liechtenstein, Norway, the EU's own-code territories (GF GP MQ RE YT MF AX), the UK, Gibraltar, Jersey, Guernsey, the Isle of Man and Switzerland - 43 `country_info` rows with `is_active` false (minty-db patch `2026-12-09_country_availability.sql`; the rehearsal's 03 check R20 and `pettycashv3_data_post_build.sql` keep it after a rebuild). `GET /dial-codes` (2026-12-09) is every country's dial code, active or not,
for the phone picker: a phone number is not where the business is. Create and update refuse an
inactive country with a 400 "Minty isn't available in that country yet." (`COUNTRY_UNAVAILABLE`);
a company already in one may send its own country back.
`GET /plans` — the module price list for Step 2's summary, **from `billing_plan`, not
Stripe** (`services/plans.py`).

## Resume: `/state` and `/saved-step` (`services/state.py`, `steps.py`)

**The `entities` row is the source of truth, not the browser.** `GET /state?entity_id=`
rebuilds the whole picture from the database — modules, Xero and the opening balance from ONE
`entity_setup_summary` row (a Postgres view, so the tests that read `/state` run in the
Postgres pass only; the live Xero revoke check runs first), and the Step 6 flag from
`entity_pettycash_settings.pettycash_account_id` (the view has no such column; c5a05 added
one and was withdrawn 2026-10-14) — entity, name, country, currency, phone,
email, status, `modules`, `xero` (connected? tenant), `sales_methods`, `opening_balance`,
`invites` (best-effort: a cashier who may not list invitations still gets a state),
`saved_step`, `current_step`, `max_reached` — so a cold resume
(new browser, cleared storage) lands correctly.

Two numbers, two meanings, one 1–9 scale:
- `saved_step` — the frontend's step id, stored verbatim by `POST /saved-step` ("Save and
  Exit"); `is_valid_step` refuses anything but an integer 1–9 (stricter than Flask, which
  truncated `2.5`).
- `current_step` — `derive_current_step`: the furthest step the **saved data** justifies
  (live company → All Set; no modules → Modules; no Xero → Accounting; Petty Cash chosen
  but account codes missing → Sales; Bills chosen → Bills; else Invite). The wizard uses
  it only to raise the ceiling of unlocked steps — its own landing order differs on
  purpose, and the module docstring records the bug that trusting it caused.

Step ids: 1 Basic, 2 Modules, 3 Invite, 4 Accounting, 5 Sales, 6 Account code, 7 Others,
8 Bills, 9 All Set.

## The company (`services/entity_create.py`, `resolve.py`)

`POST /create` — creates the company owned by the caller with its default settings (sales
methods: **Cash only** — no electronic or delivery method is seeded, so the wizard's lists start
empty until its Auto Fill);
idempotent on (member, name, `status = onboarding`) so a retry resumes the abandoned row
(`created: false`). `PUT /entity/{id}` edits an in-progress one. Both set
`entities.timezone` from the country (`minty_shared.time.country_timezone`, the tracker's map;
owner, 2026-11-04) - a sent `timezone` is ignored, and a country the map lacks keeps the stored
zone with a warning in the log. Create derives the currency from the country when none is
sent (as edit always has) and sets the creator's `user_entity.joined_at`. **The creator is the
company's subscriber** (owner, 2026-11-13; minty-db v0.9 `entities.subscriber_user_id`). Only
they may activate or change its subscription until they hand it over, and minty-subscription-api
enforces that. A resumed company with no subscriber gets its creator, never over one already set. **Create requires a
country and a currency** (owner, 2026-10-19: Step 1 no longer pre-fills Hong Kong / HKD): no
country is a 400 `"Choose the entity's country."`, and no currency sent or derivable from the
country's registry row is a 400 `"Choose the entity's currency."` — both before the company is
created. A name over 100 characters (after the trim) is a 400 `"Entity name must be 100
characters or fewer."` on create as on rename (`NAME_MAX`, 2026-10-26; create had no limit
before). **Names need not be unique** (owner, 2026-11-16, as in Xero: a company is its id, the
name a label; it was unique per person from 2026-11-03 and across every customer before):
create and rename never refuse a name another company already has, the acting user's own
included. Create still resumes an in-progress (`onboarding`, unarchived) company of the same
name and member rather than making a twin (below). `PUT /entity/{id}` does not require a country or currency (a partial edit stays valid). **While Xero is linked the currency is locked** (2026-11-24; `xero_lists.xero_connected`: an organisation held and not `disconnected`, so a disconnected company or one mid-matching is not locked): a different currency is a 409 `"This entity is connected to Xero, so its currency stays the same as Xero's. To change it, disconnect Xero first."` (`CURRENCY_LOCKED`, accounts-api's Settings sentence), the same one sent back is fine, and a country change keeps the currency (no derivation, no denomination swap). `GET /state`'s `entity.currency_locked` says so for Step 1. **Past onboarding the currency is fixed** (the owner, 2026-12-09; `api_entity.currency_fixed`: status not `onboarding` and a currency set, checked before the Xero lock): a different currency is a 409 `"This entity's currency can't be changed once setup is finished."` (`CURRENCY_FIXED`, accounts-api's Settings sentence), the same one is fine, a country change keeps the currency; a company with no currency may set one once. accounts-api's connect refuses an organisation whose currency isn't the company's. Country and currency
are **resolved against the registries** (`resolve.country_code` accepts alpha-2, alpha-3
or a unique name; `currency_id` only queries once the value is a uuid) and never stored
unvalidated — they are foreign keys; phone and email are checked the way the wizard does.
The phone (`resolve.contact_phone`, since 2026-10-12) is **E.164**: `+<dial code><number>`,
spaces, dashes, dots and brackets dropped, the domestic trunk 0 dropped (except +39/+378), and
the code must be a `country_info.phone_code` (so a database without
the dial codes in `Minty/scripts/schema_migration/pettycashv3_data_post_build.sql` refuses every number). Only Hong Kong's length
is exact: 8 digits for +852, the one market Minty sells in (`PHONE_LENGTHS`, the wizard's table,
so change both together; add a code when its market opens). Every other code: at least 4
national digits and at most 15 in all. Stored as
`+85291234567`. Any miss is a 400 `"Please check the phone number and its country code."`. A
digits-only value (the pre-2026-10-12 shape) is refused. Stored rows are not rewritten: the
wizard splits an old one under the company's Country when Step 1 opens. `GET /countries`
carries `phone_code` ("+852", "" when the row has none); the picker reads `GET /dial-codes`.
The business email (`resolve.business_email`, `POST /create` and `PUT /entity/{id}`) is
English only since 2026-10-01: `resolve.EMAIL_RE` = printable ASCII minus "@", one "@", a dot
in the domain (still shallow: `a+b@sub.domain.museum` passes). A non-ASCII address is a 400
`"Email can only contain English letters, numbers and symbols."`; any other miss is a 400
`"Please enter a valid business email."` (a dotless domain is one since that date). Stored rows
are not rewritten. Invitation emails are not checked here: `POST /invite` forwards to Flask,
which refuses non-ASCII itself, and its 400 reaches the wizard unchanged (`minty_client.proxy`).

The optional business email (`entities.business_email`) is not just stored (2026-09-30): the
billing engine (`minty-subscription-api`, `notify.address_for`; Minty's copy deleted 2026-10-06) sends the company's trial
ending warning there, and a billing account with no billing email of its own mails its payment
emails - and prints its invoices' Bill to - to the business email when every company on the
account shares it. Blank means the payer's own address is used instead.

## Petty-cash setup (`api_pettycash.py`)

- `GET/POST /sales-methods` — the electronic and delivery methods, **reconciled** to the
  submitted name lists, never delete-and-reinsert (`services/sales_methods.py`; catalogue
  rows are shared and get-or-created; permission `SALES_METHOD_CREATE`). Free lists with no
  account link (owner, 2026-11-11: the one-day link to step 4's sales categories is gone, and
  the column, an unreleased minty-db v0.6, was dropped again). Which lists follow the business type
  (`sales_methods.groups`): `GET` (and `/state`'s `sales_methods`) carries `groups` -
  `non_cash` for a retail shop, a service or a general business (step 5 shows one Non-cash list,
  posted as `electronic` with `delivery: []`), `electronic_delivery` for Restaurant & Food and a
  company onboarding never asked. Petty Cash groups the same way (minty-petty-cash-api's
  `sales_groups`).
- `POST /opening-balance` — the starting cash and the date reporting starts, saved as
  `entity_pettycash_settings.opening_balance` / `start_date` (the row is created if Step 6
  has not made it yet; `services/opening_balance.py`). No report is written: Minty's first
  report opens at the amount, defaults to the date and may not start before it. Refused
  with 409 once the company has any report, a draft included (the user, 2026-12-11; was
  "posted" only - one rule with minty-petty-cash-api and the hub's Petty Cash Settings, checked
  on the locked settings row): "Your first report has already started, so the opening balance
  can't change."; a negative or non-numeric amount, an
  amount finer than the currency's `decimal_places`, or a company with no currency yet is
  400. A **blank amount is refused, not saved as 0** (2026-10-26): no amount key, `null`, `""`
  or whitespace is 400 `"The opening balance is still empty. Add the amount to continue."`
  (the wizard skips the call while its field is blank). Flask's fallback (`save_opening_balance`) does the same.
  A save also clears `opening_skipped_at`. **A date still to come is taken** (the user,
  2026-12-12; was a 400): Minty's first report is the start date's and no other day's, so it opens
  on that day (minty-petty-cash-api enforces it).
- `POST /opening-balance/skip` (2026-11-26, the user) — step 5's "Skip for now": the balance stays
  **not set** (`opening_balance` / `start_date` NULL, never 0) and `entity_pettycash_settings.opening_skipped_at`
  (minty-db v0.20) records the skip, under a row lock. `{skipped: true}`; a company that already has
  a balance keeps it and gets `{skipped: false}`. `GET /state` carries `opening_skipped`, and step 5
  counts as done when the balance is saved **or** skipped, so the wizard resumes past it. The first
  petty cash report then asks for the date and the amount (minty-petty-cash-api `PUT /opening-balance`).
- `GET/POST /account-codes`, `POST /contacts`, `POST /contacts/create` (a new Xero
  contact), `GET/POST /bill-codes` — the expense accounts, the petty-cash contact mapping
  and the bills' account codes (`services/xero_lists.py`; ported from Flask 2026-11-06, Phase
  4 of the Flask retirement - proxied until then). Flask's answers, statuses and sentences;
  `COA_VIEW` to read, `COA_UPDATE` to save, `CONTACT_CREATE` for a new contact (403
  `{"error": "Access denied"}`); no Xero yet or no working token is 409
  `{error, connected: false}`. The token comes from accounts-api and Xero is called through
  `core/xero_client.py` - this service never refreshes one.
  - `GET /account-codes` asks Xero live (accounts and every page of contacts), as Flask did,
    because only Xero's answer marks the system accounts it leaves out (the Director list, the
    codes). Xero not answering is a 502 with a sentence (Flask showed empty lists).
  - `POST /account-codes` asks accounts-api's one sync first (`POST /api/internal/xero/sync`),
    then resolves each chosen Xero id to its stored row (a choice still missing is 409 naming
    it; Flask kept the old value silently); a key absent keeps its column, an empty one clears
    it; the discrepancy bank mirrors the petty cash bank; `addition` is the Cash Addition Bank
    Account (`cash_addition_bank_account_id`, minty-db v0.35; the user, 2026-12-21: the bank a
    company cash addition comes from, which may be the deposit bank but never the petty cash
    account - 400 "Petty Cash Account and Cash Addition Bank Account cannot be the same."), read
    back in `mapping_defaults.addition`; a save with no `addition` key fills an empty one from the
    deposit bank (an older page); the ticked codes are exactly the
    posted ones, at least one when the company has any. With no `expense_codes` key (the Xero
    path's step 6, 2026-11-11: X3 chose them) only the mapping is saved, the ticks stay as
    they are and the answer's `expense_codes` is null.
  - `POST /contacts` resolves from the stored contacts, asking the sync once only when one is
    missing. A company banking all its sales (step 4) keeps no cash-sale contact: it is cleared
    whatever is posted (2026-11-11). `POST /contacts/create` makes a supplier in Xero and stores it
    (`category = expense_contact`); Xero refusing is 502.
  - **`GET`/`POST /petty-cash-codes` (owner, 2026-11-18):** Petty Cash Settings' Account Code for a company keeping its books in Minty (a Xero company is 409: it chose them in X3). Step 4's expense accounts with a code (`_payment_list`, as `/bill-codes`) as `{codes: [{code, name}], selected_codes}`, ticked from Petty Cash's `account_module` rows, else the old `entity_account_xero.is_active` (as the sheet set them). The save ticks exactly `selected_codes` in both tables (minty-petty-cash-api reads `entity_account_xero`): none is 400 "Pick at least one account code.", a code not listed 400, no expense account 409. COA_VIEW / COA_UPDATE. Tests: `test_petty_cash_codes.py`.
  - **`/bill-codes` follows Accounting Setup (owner, 2026-11-11):** the list is step 4's expense
    accounts (`accounting.payment_accounts`) - a Minty company's own (4.4), a Xero company's ticked
    in X3 (or by the old wizard) - with no Xero call. Each is ticked by its old
    `entity_bill_account_xero` row when one exists (what minty-payment-request-api reads), else by
    Payment Request's `account_module` row; `default_all` is true only when none has either.
    `POST` ticks exactly the posted codes among them (at least one: "Pick at least one account
    code.") and writes **both** tables - `account_module` PAYMENT_REQUEST (`is_active`, made
    for a Xero account that has none) and the old rows (made when missing, and turned off for any
    account step 4 doesn't list). A company with no listed account is 409 "Add an expense account
    in Accounting Setup first." **No default account code (owner, 2026-11-18):** neither route reads
    or writes `is_default`; a posted `default_code` is ignored.

## Accounting Setup - step 4 with Xero optional (`api_accounting.py`, `services/accounting.py`)

New 2026-11-10 (Figma `LGkVZqcyxSIh6pp5ihDjXw` node 348:1007; the design is Minty's
`docs/modernisation/xero_optional_database.md`; the columns are minty-db v0.5's EXPAND). Step 4
asks how Minty keeps the books; on its own, the company answers two questions and picks its own
accounts, with no Xero at all. Every route passes `entity_for_member` first, then the role check
(`COA_VIEW` to read, `COA_CREATE`/`COA_UPDATE`/`COA_DELETE` to change; refused is 403
`{"error": "Access denied"}`). Refusals are `{"error", "fields"?}` with Part 11 sentences: 400 for a
field, 409 for a code or name another active account holds.

| Route | Screen | What |
|---|---|---|
| `GET /accounting?entity_id=` | all of step 4 | the answers (`mode`, `business_type`, `uses_sales_cash`, `business_answered`), `accounts.sales`/`accounts.expense` (hidden system accounts left out; each row's `auto_filled` = an Auto Fill row nothing uses yet, what Revert would take out - 2026-11-11: a kept Cash Over / Short made Revert look as if it filled again; each row's `kept` = an account Petty Cash Settings uses, which 4.3 / 4.4 draw ticked, with no untick and no Edit / Remove - the user, 2026-12-22), the five `slots` with their `options` (right types only), `slots_ready`, `next_code` per type, `types` |
| `POST /accounting/mode {mode}` | 4.1 | `minty` or `xero` -> `entities.setup_mode`. Refused (409 _Choose what best describes your business first._) until the business type is saved (the user, 2026-12-21: asked before Connect with Xero); choosing `minty` then adds the business type's accounts as `/business` does on the Minty path (`_minty_path_accounts`). `minty` is refused (409) while a Xero org is linked. `xero` is free during onboarding (owner, 2026-11-11, no question asked): it removes every account Minty made for the company (`source` template or user, not the hidden system rows - the business type's set, Auto Fill's and the person's own; `_clear_own_chart`) and the daily-closing choices that pointed at them, in one transaction. Refused (409, nothing changed) only when a report expense or bill line already uses one: _This entity's reports or bills already use its accounts in Minty, so it keeps using Minty on its own for now. Connect Xero from Settings once setup is finished._ (the hub's matching) |
| `POST /accounting/business {business_type, uses_sales_cash}` | step 4's first screen (before 4.1, both paths; 2026-12-21) | `fnb`/`retail`/`service`/`general`, or `other` = "None of these" (minty-db v0.37; it was null) - **required**: null, empty or anything else is 400 _Choose what best describes your business._ (`fields.business_type`). `other` takes the General set's suggestions and reads as "None of these" did (`template_set`, `none_of_these`). `business_answered` is `business_type` set. The cash question is required for every company and "Not sure" arrives as `true`. On the Minty path the template's shared system rows (Petty Cash, Bank, Amount Due to Director) are added then, hidden, and fill their daily-closing accounts. Since 2026-11-11 (owner: no sales screen) the set's ticked sales accounts are added too (`_sales_from_set`), so Cash Sales fills its daily-closing account; changing the answer removes the old set's unused sales rows (and releases its cash-sale slot) before adding the new set's. The company's Cash sales method (`entity_sale_setting` for `sale_info.value_name = 'cash_sales'`) follows the answer: `false` ("We bank all sales") turns it off, `true` on (linked if missing); such a company's `GET /accounting` has no `cash_sale` slot (owner's brief, 2026-11-10) |
| `POST /accounting/sales-accounts {cash, electronic, delivery}` | the sales accounts screen (owner, 2026-11-17; Figma 464:73 row 1) | Three booleans, each required (400 otherwise); none true is 400 "No sales account is ticked yet. Tick at least one to continue." (`fields.sales_accounts`). COA_UPDATE. Screen only: no account is made or removed. `cash` is `uses_sales_cash` - a change runs 4.2's cash effects (the Cash method, and on the Minty path the set's sales rows and cash-sale slot); `electronic`/`delivery` are `entities.sells_electronic`/`sells_delivery` (minty-db v0.11). An unticked list's methods go as step 5's save would take them out (Minty's switched off, the company's own deleted unless a report used it). Answers the step's answers. `GET /accounting`, `/state`'s `accounting` and the sales-methods read carry `sells_cash`, `sells_electronic`, `sells_delivery` (in effect: NULL = the business type picks - Restaurant & Food both, retail/service/general Electronic only, "None of these" (no type, the cash question answered) neither - owner 2026-11-18; a company from before the questions both) and `sales_chosen`. On the Minty path each ticked account with no code yet is linked to its code (minty-db v0.12, owner 2026-11-17): Electronic Payment to 4012 Credit Card Sales, Delivery to 4013 Delivery sales, else 4014 Sales - others (2026-12-21, the 14 Dec chart: F&B has 4013, General 4014), the sheet's row added when the set did not add it; a business-type change releases the set's links with its rows and links the new set's; a retail or service business (no delivery row in the 14 Dec chart) links none |
| `GET /accounting/autofill?kind=` / `POST {kind, template_ids}` / `POST /accounting/autofill/revert {kind}` | 4.3, 4.4 | the company's template set for `sales` or `expense` (its business type, or General for "None of these"; its cash answer; its country or every country), ticked where the template says; adding skips a row already there and refuses one whose code or name is taken; each added account shows in the modules its row ticks (`pettycash_default` / `payment_request_default` -> `account_module` and the old `entity_account_xero` / `entity_bill_account_xero` rows, inactive where unticked), and a row with a `pettycash_role` (e.g. Cash Sales) fills that daily-closing account when it is still empty (2026-11-10, the accounting team's sheet); an account the person adds is in both modules; Revert removes the Auto Fill rows nothing uses. The templates are Minty's `docs/schema/seed_account_templates.sql` |
| `POST /accounting/accounts {code, name, type, description?, role?}` / `PATCH /accounting/accounts/{id}` / `DELETE /accounting/accounts/{id}` | 4.3b, 4.4a, 4.5a | one account: code (letters, numbers, dots, dashes; up to 10; a bank account may have none), name (up to 80 until CONTRACT widens it), type; `role` also chooses it for that daily-closing account. An account from Xero is changed in Xero (409). Removing deletes an unused account and refuses a used one (409, owner 2026-11-18); a system account can't be removed |
| `PUT /accounting/accounts {kind, template_ids, accounts: [{id?, code, name, type, description?}]}` | 4.4's Save & Next (2026-11-20; the screen holds every change until then, as X3 does) | The list as the screen holds it, applied in ONE transaction (`accounting.save_accounts`), reusing the per-change rules: every Minty-made account of `kind` (not a hidden system row, not from Xero) left out of `accounts` is removed as `DELETE` removes it - a used one refuses the WHOLE save, 409 with `USED_ACCOUNT` ("<name> is already used in your records or Petty Cash Settings, so it can't be deleted.", D1/D2); a row with its `id` is kept and, when a field changed, edited as `PATCH` edits it (a type outside `kind` is 400 "That type can't be used for this account. Choose one from the list."); `template_ids` are added as `POST /autofill` adds them (one already there is skipped); a row without an `id` is added as `POST /accounting/accounts` adds it. Order: removals, edits, Auto Fill rows, new rows (a code a removal frees can be taken). Any refusal - a field (400), a code or name taken (409), an id not among the company's own accounts of `kind` (404 "That account isn't in this entity. Reload the list and try again."), a template not offered or a malformed body (400) - writes nothing. COA_UPDATE always, plus COA_DELETE when something is removed and COA_CREATE when something is added (the per-change routes' permissions). Answers the whole step (`GET /accounting`). The per-change routes stay |
| `POST /accounting/xero-accounts {kind, account_ids}` | X3 (Xero path, 2026-11-10; X2's sales screen removed 2026-11-11, the route still takes `sales`) | Exactly these of the synced Xero `sales`/`expense` accounts are Minty's: Petty Cash's `account_module` rows (`is_active`), and for expenses `entity_account_xero.is_active` too (`xero_lists._tick_codes`, the apps' old reader). 400 for none ticked ("Tick at least one sales account to continue."), a row of the wrong kind, a Minty-made or another company's row; 409 when not connected (a kept org after a disconnect is not). Answers the whole step (`GET /accounting`), whose rows now carry `used` |
| `POST /accounting/xero-refresh` | Refresh from Xero (X2-X4) | accounts-api's one sync (`core/xero_client.sync`), then the whole step again; 502 _Xero didn't send your accounts just now. Try Refresh again in a moment._; 409 when not connected |
| `POST /accounting/slots {role, account_id \| null}` | (4.5, removed from the wizard 2026-11-11; kept for the route's callers) | `petty_cash`, `bank`, `cash_sale`, `discrepancy`, `director` -> `entity_pettycash_settings`; an account of the wrong type is refused, and petty cash and the bank can't be one account. Petty cash also fills `discrepancy_bank_account_id` (as the old step 6 did; Petty Cash and finalize read it). The bank also fills `cash_addition_bank_account_id` while that is empty or still the old bank (2026-12-21: cash is added from the deposit bank until Petty Cash Settings chooses another; on the Minty path the template's Bank row fills both). Missing ones only warn: Petty Cash asks again before the first closing |

Expense accounts show under two headings from their type (`group`: `direct_costs` =
`cost_of_sales`, "Cost of what you sell"; `expense`/`overheads` = `running_costs`), never a stored
group (decision 19). **Until each module's own release moves it, an account made here is written
for the old readers too:** `account_info`'s old `type` (Xero's spelling), `xero_code` and `status`
beside Minty's `code`/`account_type`/`record_status`/`source`, and an expense account also gets
Petty Cash's tick (`entity_account_xero`), a Payment Request bill code (`entity_bill_account_xero`
with no Xero id, like a hand-added code) and its `account_module` rows.

**The business type is required (the user, 2026-12-21; minty-db v0.37).** Step 4 asks it first on
both paths, before 4.1; `/state` keeps a company on step 4 until it is saved, even with Xero
connected; finalize refuses without it (`setup_gaps`: _Choose what best describes your business._,
step 4, modules or not), and the database refuses a live company without one
(`ck_entities_business_type_live`). Live companies without one were set to `other`.

The rest of the wizard follows `setup_mode`: `/state` carries `accounting` (the answers) and
moves a Minty-only company past step 4 once the business questions are answered (its accounts
are chosen inside step 4); finalize asks it for neither Xero nor the Xero-only accounts and
contacts, only the business answers, and it goes live as `disconnected` (the only live value
before CONTRACT) while the trigger keeps `xero_status = 'not_connected'`; step 8's bill codes are
its own expense accounts, with no Xero call. With a mode chosen (a Xero org sets `xero`), `/state`
counts Petty Cash's step (5) done once its opening balance is saved, since step 4 chose the
accounts (2026-11-11). Step 5's sales methods refuse a method named Cash (400 "Cash is set by your
answer in Accounting Setup."): Cash follows step 4's cash answer only.

## Invitations (`services/invites.py`)

`GET /invite` lists pending invitations (`USER_VIEW_ALL`) with `expires_at` and `expired`
(Step 3 shows "Expires in N days" / "Expired"), `POST /invite/cancel` marks one `revoked`
(never deleted). **Sending stays in Flask** (`POST /invite` and `POST /invite/resend` proxy -
resend gives a fresh link and expiry, with Flask's cooldown as a 429 `{error, retry_after}`)
— mail has no single-writer constraint, but the templates and the accept flow live there.

**Minty's own team are invisible to customers** (the owner, 2026-12-21; `minty_shared.staff`,
v0.37): an invitation to an address on `@oliveandvinehk.com` or `@dailyminty.com` is left out
of `GET /invite` and `/state`'s `invites` unless the caller is on one of those domains too, and
a customer's `POST /invite/cancel` on one is 404 "Invitation not found." (as if it did not
exist). The team see every invitation as before. Resend is accounts-api's, which applies the
same rule.

## Proxied to Flask (`api_modules.py`, `api_billing.py`, `core/minty_client.py`)

`POST /modules` (the map is a projection of subscription state — Flask owns it) and
`POST /xero/disconnect` are forwarded as the caller with Flask's own status code.

## Proxied to minty-subscription-api (`api_billing.py`, `core/subscription_client.py`)

Since 2026-10-06 `GET /payment-method` and the seven `billing/*` routes (`payment-methods`
GET, `payment-methods/setup-intent`, `payment-methods/confirm`, `payment-methods/default`,
`accounts` GET/POST, `authorize` — Stripe customers, SetupIntents, cards, consent; every card
is confirmed in-app onto a billing account; the hosted-Checkout `payment-method/setup` and
`/complete` proxies were removed 2026-10-01) go to `SUBSCRIPTION_API_URL` on the same paths.
**The two card steps name the company (2026-12-08):** `setup-intent` and `confirm` take
`entity_id`. Before anything goes on to Stripe, this service checks it through `entity_for_member`
and refuses anyone but its subscriber: 403 "Only this entity's subscriber can confirm its
billing.", the same sentence `authorize` gives. `entity_id` is taken out of the body before it is
forwarded. The subscription API's routes stay person-scoped, as the payer portal uses them
(`tests/test_billing_gate.py`). This closes the 2026-12-08 gap where an invitee had a card stored
before `authorize` refused them.
`core/subscription_client.py` is the only module that calls that service; it reuses
`minty_client`'s transport (`base=`): the caller's bearer forwarded verbatim, the same timeout,
the same 502/504 answers.

## The sidebar's My Profile sheet (`api_me.py`, proxied since 2026-11-03)

The wizard draws `@minty/shared`'s sidebar, whose My Profile sheet reads and saves the
person's own profile and lists their subscriptions, and its cat button sends "Talk to Minty" messages. Neither Flask's nor the subscription API's
CORS admits the onboarding origin, so the wizard reaches them through four pass-through
proxies here (the caller's bearer forwarded, the upstream's status and body relayed unchanged;
nothing is validated here):

- `GET /me/profile[?entity=]` → Flask `GET /api/me/profile` (`entity` forwarded only when sent;
  Flask answers 403 for a company the person may not see).
- `PATCH /me/profile[?entity=]` → Flask `PATCH /api/me/profile`, the JSON body
  (`{first_name?, last_name?, email?}`) forwarded as is; Flask validates (400/422 with the
  sentence to show).
- `GET /me/subscriptions[?page=&per_page=]` → minty-subscription-api `GET /api/me/subscriptions`
  (paging forwarded only when sent, for that service to validate).
- `POST /me/contact` → accounts-api `POST /api/me/contact`, the "Talk to Minty" chat's message
  forwarded as is: since `@minty/shared` v0.49 (2026-12-04) a multipart form - the answers plus a
  `files` part per attachment, passed on as a form with each file's name, content and type
  (`minty_client.forward(data=, files=)`; `requests` sends a form without files urlencoded) - or
  the old JSON body. accounts-api takes the sender from the token, validates the answers and the
  files, and mails them (403/422/429/502 with the sentence to show).

They are not Flask onboarding paths. Both upstreams accept the onboarding-scoped token (Flask's
`hub_api.guard` and the subscription API's `SelfBearerAuth` check the signature and the person,
not `scope`).

## Finalize (`api_billing.py`, implemented here since 2026-10-06)

`POST /finalize {entity_id}` — called on arrival at All Set. Membership via
`entity_for_member` (400/403/404). First the setup rule (`setup_gaps`, from
`entity_setup_summary`, only when a module is on): a company keeping its books in Minty on its
own (Accounting Setup, above) needs only its business answers; otherwise Petty Cash needs Xero
plus daily closing's accounts (four for a company banking all its sales, else five; the
discrepancy bank follows petty cash) -> step 6, Account Code (2026-11-11: step 4 no longer maps
them), and the director, discrepancy and (with
cash sales only) cash-sale contacts -> step 7, read from `entity_pettycash_settings` (2026-11-11); with Petty Cash on (either way), each ticked Electronic Payment / Delivery sales account needs at least one method -> step 5, "Add at least one payment method, or untick Sales - Electronic Payment." / "Add at least one delivery method, or untick Sales - Delivery." (`sales_methods.missing_methods`, the user 2026-12-11; `POST /sales-methods` itself still takes an empty list, so step 5's Save & Exit keeps a draft); Payment Request needs Xero plus at least one ticked bill account code (no default code since
2026-11-18). Anything missing is a 409 `{"error", "missing": [{"step",
"message"}]}` and the company stays `onboarding` - All Set lists each with a way back to its
step. Then a company still `onboarding` flips to `connected` (a Xero
org is linked) or `disconnected`; then **every** finalize calls the subscription API's
`POST /api/onboarding/trials/start {entity_id}`, so a retry reaches it. A non-200 answer fails Since 2026-12-12 (the owner; per-module activation in minty-subscription-api) the trials it starts are CONFIRMED to continue only when billing was authorised (card saved + `/billing/authorize`); a later `/billing/authorize` confirms them then. Saving a card alone confirms nothing.
finalize with that service's own status and `error` sentence (the company stays live; the
wizard's Try again redoes the trial start); success is `{"status": "success", "trial_end":
iso | null}`. Both halves are idempotent. Flask's `/api/onboarding/finalize` no longer exists.

The trials it starts have **no subscriber** (2026-10-08): `trials/start` establishes no
payer, because a free trial commits nobody. The wizard's door onto the billing relationship
is the proxied `POST /billing/authorize` on step 2, and it may be skipped - nothing here
changes, but a company that skipped it goes live with trials that expire rather than convert
until an admin confirms billing in minty-web. The proxied `POST /billing/withdraw {entity_id}`
(2026-12-21, step 2's Remove on the card) undoes it: the company comes off the card (which stays on
the billing account) and its trials lapse at their end again.


## Settings' accounts and contacts (`onboarding/internal.py`, `services/chart.py`; owner 2026-11-12)

The ONE implementation of a company's accounts and contacts add / edit / delete - the wizard's
account steps and the hub's Settings share it (`accounting._create`, `_apply_update`, `_retire`:
the checks, the old readers' rows, the module rows, the daily-closing slots). The hub reaches it
through accounts-api (`/api/me/company/accounts|contacts`), which calls
`/api/internal/chart/{accounts,contacts}[/<id>]` with a service assertion (scope `company-chart`,
claims `entity_id` and `user_id`; anything else 401). The person's rights are checked again here.

- **Who owns what.** Every row is the company's own copy, so any is edited or deleted (owner,
  2026-11-12): `source` `user`, `xero`, and `template` (its copies of Minty's starter chart and
  template contacts; Minty's `account_template` is never touched). Only the hidden system rows stay
  out. The read marks each row `own`, `source`, `in_xero`, `used`, and carries both codes (the user,
  2026-11-24 - Minty Code + Xero Code): `code` is Minty's, `xero_code` Xero's once the account is linked
  (empty otherwise); it also sends the types and each type's next free code (`minty_shared.accounts`).
- **Minty's accounts** (owner, 2026-11-12): the read's `minty_accounts` are the starter chart
  (`account_template`) for the company's country, every business type's, one per name, less the
  hidden system rows and any the company has; `POST {template_id}` adds one as Minty's copy
  (`accounting._from_template`: its module and daily-closing defaults, as Auto Fill); a code
  already taken is refused (409), one no longer offered is 404.
- **No bank account is made by hand** (the user, 2026-12-09): `chart.add_account` without
  `template_id` refuses `type: "bank"`, and `edit_account` refuses turning another type into bank
  (422, `fields.type` "Choose the account type to continue."); a bank account keeps its type, and
  Minty's own bank accounts (`template_id`) are still added. The read's `types` keeps Bank (the list
  groups by it).
- **Live on Xero, no account is added, changed or deleted here** (the user, 2026-11-23): while
  `xero_connected`, `chart.add_account` / `edit_account` / `delete_account` and the wizard's
  `POST`/`PATCH`/`DELETE`/`PUT /accounting/accounts` answer 409 "This entity is connected to Xero,
  so accounts are added and changed in Xero. Make the change there, and Minty follows." with no Xero
  call. The reads still carry the role's `permissions`; the page reads `xero_live` to hide the
  buttons. Accounts are never merged (the user, 2026-11-24); contacts keep accounts-api's Merge.
  Contacts are unaffected (below).
- **With or without Xero.** A live company (`xero_connected` + a token) writes to Xero only for a
  contact: `POST /Contacts` makes a new one (C5), and `chart.set_contact_status` sends `ContactStatus`
  `ARCHIVED`/`ACTIVE` when a linked contact is archived or restored (owner, 2026-12-02). Accounts are
  never written to Xero (A1), and a contact rename never is. Xero's refusal is a sentence (422 for a
  new contact, 409 for an archive or restore), unanswered 502, and nothing changes in Minty. A live
  company with no token: 409, reconnect.
- **A contact is never deleted, only archived** (owner, 2026-12-02: like Xero), used or not: the
  internal contact address has no `DELETE` (405) and `chart.delete_contact` is gone. The sync's own
  clean-up at connect/reconnect (accounts-api `connect.py`) still deletes unused rows Xero lacks.
- **A used account can't be deleted** (owner, 2026-11-18): refused with 409, checked before
  Xero is told anything. Settings' refusal says what uses it and offers Archive (the user, 2026-11-27):
  "<name> is used by 12 expenses and 3 bills. Archive it instead." with `can_archive: true` (a bill counts
  once however many lines name it), or "<name> is used in Petty Cash Settings. Choose another account
  (contact) there first." with no archive; the reads carry the same sentence per used row (`used_note`,
  `can_archive`). The wizard's own delete keeps `USED_ACCOUNT` ("<name> is already used in your records
  or Petty Cash Settings, so it can't be deleted."). "Used" is accounts-api's rule (`xero/services/usage.py`): an expense line,
  a bill line (by id, or by code on a line saved before `bill_line.account_id`), daily closing's
  accounts or contacts, or a record combined into it (`merged_into_id`); accounting's `_used`/`_held`
  and chart's `_contacts_used`. An unused account is deleted (Minty only). Rows archived before that
  day (the old rule) still come back when added again. A contact's read still carries `used_note` /
  `can_archive`; a `used_note` with `can_archive: false` is the Petty Cash Settings sentence, which
  Settings' Archive dialog shows instead of archiving.
- **No duplicate contacts.** Names are unique per company among active ones (case and inner spaces
  ignored; 409 naming the existing one). A live company's new contact links to Xero's contact of
  that name - the stored copies, then a live `GET /Contacts?searchTerm=` narrowed to the exact name
  (owner's decisions doc C5, 2026-11-19) - before making one there as a supplier; a Minty-made
  contact met while live goes into Xero then (`find_or_make_contact`, also behind the wizard's
  `/contacts/create`). Xero not answering the search adds nothing (502). Linked to an existing Xero
  contact, the contact takes Xero's name (case and spacing as Xero has them) and its bills follow
  (the user, 2026-11-27).
- **An edit keeps the Petty Cash tick** (2026-11-27): `_old_rows` sets `entity_account_xero.is_active`
  only when it makes the row; an edit updates its name and type only (every edit re-ticked it before).
- **Deleted, then added again: brought back, never a twin** (owner, 2026-11-12). An account added
  with the code, name and type of one the company deleted - or a contact with the name of one - is
  that one: Minty's archived row restored (its name kept; modules and old-reader rows on again), or,
  its row gone, the archived Xero copy linked to a new row as it stands ("<name> is back."). Adding
  never writes to Xero: a contact still archived there is restored in Xero at its first publish
  (owner, 2026-12-02).
- **Archive and restore** (the user, 2026-11-27): `POST .../accounts/<id>/archive` (COA_DELETE) sets
  `record_status = 'archived'` - Xero's `status` untouched, so it is never taken for an account Xero
  archived (A3) - and turns off its Petty Cash tick, bill code and module rows: out of every picker, still
  shown on old records (they read it by id). `.../restore` (COA_CREATE) brings it back, refused 409 when
  another account took its code or name. Accounts: not while live on Xero. Contacts
  (`.../contacts/<id>/archive|restore`, owner 2026-12-02): used or not, live or not - off the supplier
  lists, refused 409 on a name another contact holds (restore) or one daily closing uses (archive). A
  linked contact of a live company is archived/restored in Xero first (`set_contact_status`; Xero's
  refusal = 409 with its sentence, nothing changed) and its stored `xero_contact` copy follows; a linked
  one waits while a matching is open (`MATCHING_OPEN`); offline only Minty changes, marked
  `minty_changed_at`. The reads list them apart (`archived_accounts`, `archived_contacts` - one archived
  in Xero too is listed). A connected company's chart is Xero's: an account or contact archived while
  disconnected comes back at the sync (accounts-api `sync.apply_accounts` / `apply_contacts`).
- Tests: `tests/test_chart.py`.

## Tests

`tests/test_state.py`, `test_entity.py`, `test_pettycash.py`, `test_invites.py`,
`test_reference.py`, `test_accounting.py` (Accounting Setup; `PUT /accounting/accounts`: one call applies every change, any refusal writes nothing, Xero and system rows left alone, a cashier refused), `test_routes.py` (every path is
registered; 30 ported, 17 proxied, 47 in all, 2026-11-10), `test_me_proxies.py` (the My Profile proxies), `test_finalize.py`, `test_char_schema.py`
and `test_schema_name.py` (the schema), `test_settings_guard.py`; 399 passed + 1 skipped on
2026-10-06 (SQLite and Postgres) against Minty's `01_schema_rebased.sql` (`MINTY_REPO`).
**The contract (2026-12-07):** `docs/openapi.json` is the committed OpenAPI document (44 paths); `test_contract.py`
fails when it differs from what `/api/onboarding/openapi.json` serves, so a changed path, parameter, status or
schema - or a django-ninja/pydantic upgrade that reshapes them - is a deliberate diff: `manage.py export_openapi`
writes it (`--check` only compares). Routes that answer an untyped dict are pinned only as far as the document
describes them; the `/api/internal/chart/*` views are not in it. Same rule as minty-subscription-api. End to end:
`minty-onboarding-web/e2e` (`stack`, `resume`, `xero`, `walk`).

**Connecting Xero later (Settings Phase 2, 2026-11-11).** `accounting.minty_on_its_own` is
`setup_mode = 'minty'` alone - an organisation recorded while minty-accounts-api matches the
company's accounts leaves it Minty's until matching's Finish sets `'xero'`. Finalize never marks such
a company `connected` (only matching does, once its accounts and suppliers are in Xero).

## Accounts stay in Minty (the owner's decisions doc A1, A3, C4, 2026-11-19)

- **A1**: an account added while Xero is off (Settings' General, `chart.add_account`) is never created in
  Xero - it is mapped on the matching screen. Xero's archived account of the same code and name is neither
  restored nor linked. While live, no account is added here at all (the user, 2026-11-23).
- **Disconnected = Minty-only** (the user, 2026-11-27; replaces 2026-11-19's "linked accounts are changed
  in Xero only"): while the company is not live, `chart.edit_account` / `delete_account` and the wizard's
  `update_account` / `delete_account` change and delete a linked account like Minty's own. The stored link
  stays (`xero_account_id`, and Xero's code: `_apply_update` changes only Minty's code, `_bill_row` only
  the name and type of Xero's bill-code row) for the matching at reconnect, where Xero's details win.
  While a matching is open a linked row waits: 409 `MATCHING_OPEN` ("The Xero matching is still open.
  Finish or close it in Settings, under Integration, then try again."). The reads carry `matching_open`.
  Every add or edit while the company holds an organisation with Xero off marks the row
  (`minty_changed_at`, minty-db v0.21; `accounting.mark_offline_change`), so the reconnect opens the
  matching for it (accounts-api `matching.needs_matching`).
- **Several accounts on one Xero account** (owner, 2026-12-09; minty-db v0.28): the matching may put
  more than one account on one Xero account (a bank account excepted), and each takes Xero's name. So
  `_clash` lets an edited account share its name with the accounts on its own Xero account (a code is
  still each account's own), and `_remove` deletes the Xero account's bill-code row only with the last
  account on it.
- **One Xero account, one row (owner, 2026-12-10).** `chart.accounts` reads accounts sharing a stored Xero
  link as one row (`_one_row_each`): the oldest stands for them, `shared` counts them, `used` if any is
  (the archived list the same). That row is read-only: `edit_account`, `delete_account`,
  `archive_account` and `restore_account` refuse a member, 409 "This account shares its Xero account with
  other accounts, so it can't be changed here." (`SHARED_XERO_ACCOUNT`). A single linked account is
  still the company's to change with Xero off.
- **A3**: `GET .../accounts` rows carry `gone_from_xero`; a linked account Xero archived or removed (the
  sync archives it here too - a trigger follows its status) stays in the list while records use it, for
  Settings to ask the person to map it.
- **C4, replaced 2026-12-02 (owner):** publish restores an archived contact by itself, in Minty and in
  Xero (petty-cash-api, payment-request-api); Settings' archive/restore of a linked contact while live
  goes to Xero too, and so does a contact added again while live (its Xero contact set ACTIVE; one
  linked to an earlier organisation is not). An account is never restored in Xero.
- **Linked contacts are renamed in Xero only while live** (the user, 2026-11-19): `chart.edit_contact`
  refuses a contact with a Xero id while live - 409 "This contact comes from Xero. Change it in Xero, and
  Minty follows." With Xero off they are renamed and archived here, marked as accounts are (the user,
  2026-11-27); while a matching is open they wait (`MATCHING_OPEN`). Archive/restore: above.
