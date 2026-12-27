# Scenarios

What the product promises, and which test holds each promise. `✗` is a known
gap (with its issue), `–` does not apply. Matrix: Odoo 19 and 20, Community
and Enterprise; upgrade from the 1.x module on 19 Enterprise.

| Flow | Happy | Edge | Fout | Rechten | 19 | 20 | UI | Test |
|---|---|---|---|---|---|---|---|---|
| Chat: stream, tools, Stop | ✓ | ✓ | ✓ 429/401/402, ✗ network | ✓ | ✓ | ✓ | ✓ | test_run_stream, scripts/browser/check_chat.py |
| Approve or skip a change | ✓ | ✓ | – | ✓ | ✓ | ✓ | ✗ | test_run_stream::test_a_write_waits_for_approval_then_runs |
| Agents: run as user or dedicated user | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | – | test_agent_build, test_runs::test_a_dedicated_user_carries_the_run |
| Every internal user may chat, also after an upgrade; a Light user stays Light (20) | ✓ | – | – | ✓ | ✓ | ✓ | – | test_access::test_an_upgrade_gives_every_internal_user_the_chat, ::test_a_light_user_stays_light_and_may_chat |
| Built-in Odoo tools | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | – | test_odoo_toolset |
| Server action as tool | ✓ | ✗ | ✗ | ✓ asks by default | ✓ | ✓ | – | test_odoo_toolset::test_a_server_action_is_a_tool, ::test_a_server_action_tool_asks_by_default |
| MCP toolset | ✓ | ✓ | ✗ server down | ✓ allow list, asks by default | ✓ | ✓ | – | test_mcp_toolset |
| Automation rule, schedule, Action menu | ✓ | ✓ | ✓ refusal never fails a save (logged, nothing runs), ✓ a failed run on a record posts a note | ✓ | ✓ | ✓ | – | test_runs, test_runs::TestRuleSave, ::test_a_failed_triggered_run_says_so_on_the_record |
| Continuous watch | ✓ | ✓ | ✓ | – | ✓ | ✓ | – | test_runs::test_a_continuous_thread_ticks_on_changes_only |
| AI fields (Community) | ✓ | ✓ | ✗ model error | ✓ | ✓ | ✓ | – | test_fields |
| AI fields (Enterprise): the AI button and the nightly cron run on AI Pro; AI properties stay native | ✓ | ✓ re-save is no human edit | ✓ | – | ✓ | ✓ | ✗ Ctrl+K hiding not run in a browser | pan_ai_pro_enterprise/tests/test_ai_fields.py |
| Control: tokens, limits, retention | ✓ tokens, ✗ cost | ✓ | ✓ | ✓ | ✓ | ✓ | – | test_run_stream, test_channel::test_retention_deletes_old_chats_and_their_runs |
| License connection | ✓ | ✓ | ✓ outage keeps plan, 401 stops | ✓ | ✓ | ✓ | – | test_license, test_confirm |
| Onboarding and menus | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | test_onboarding |
| Scan a bill: upload, mail or the Scan button fills the draft, never posts it | ✓ | ✓ credit note, discount, tax in the price, a cent, no lines, duplicate, typed values stay | ✓ 400/401/402, no key, no answer, broken file, posted meanwhile: the draft is there with the reason | ✓ uploader or "Scan as", company | ✓ | ✓ | ✓ | pan_ai_pro_account::test_bill_scan |
| Vendor and tax of a bill: VAT number, bank account, exact name; the rate's own tax | ✓ | ✓ two candidates, archived, own company, reverse charge | ✓ not found is a point | ✓ other company's vendor | ✓ | ✓ | – | pan_ai_pro_account::test_bill_lookup |
| Hostile document: another bank account, extra fields, markup, hidden characters, broken values | ✓ | ✓ | ✓ | ✓ no write, no company: refused before anything is sent | ✓ | ✓ | – | pan_ai_pro_account::test_bill_hostile |
| E-invoice: Odoo reads it, no scan, no call | ✓ | ✓ the XML inside a PDF | – | – | ✓ | ✓ | – | test_bill_scan::test_an_e_invoice_is_not_scanned |
| Scan a receipt | ✓ | ✓ two rates, other currency, submitted | ✓ | ✓ a plain employee, not a colleague's | ✓ | ✓ | ✓ | pan_ai_pro_expense::test_receipt_scan |
| Scan a CV: what is written, no judgement | ✓ | ✓ Word file, applies again, a customer's address | ✓ unsafe link | ✓ recruiter | ✓ | ✓ | ✓ | pan_ai_pro_recruitment::test_cv_scan |
| Many scans: the queue, chats first, 500 a day, waiting is not stuck | ✓ | ✓ | ✓ | – | ✓ | ✓ | – | test_bill_scan::test_many_at_once, ::test_the_daily_ceiling, ::test_waiting_in_the_queue_is_not_stuck |
| A bill's money: 200 made-up bills, right and wrong, against our own sums | ✓ | ✓ untaxed, tax or total off, one of the three missing, free line, three decimals | – | – | ✓ | ✓ | – | pan_ai_pro_account::test_bill_money |
| A hostile file: endless pages, a file that kills its worker, another vendor's order or bank account | ✓ | ✓ | ✓ given up after three workers | ✓ | ✓ | ✓ | – | pan_ai_pro::test_scan, pan_ai_pro_account::test_bill_hostile |
| A scanned record is deleted: nothing of it can be read, the cost stays | ✓ | – | – | – | ✓ | ✓ | – | test_bill_scan, test_cv_scan |
| Reading quality on real documents | ✗ not measured through this code: scripts/scan_benchmark.py with a key | – | – | – | – | – | – | – |
| Multi-company | ✓ | – | – | ✓ | ✓ | ✓ | – | test_runs::test_a_run_sees_every_company_of_its_user |
| Install, upgrade from 1.6.1, upgrade in place | ✓ | – | – | – | ✓ | ✓ | – | local matrix (not in CI); pan_ai_pro_enterprise installed on upgrade (#25) |
| Uninstall: no traceback, no `pan_ai.*` or `x_ai.*` settings left; upgrade from 1.6.1 drops the 1.x leftovers | ✓ | – | – | – | ✓ | ✓ | – | test_uninstall, migrations/2.3.1 (local matrix) |
