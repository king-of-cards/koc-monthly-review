# KPI names: old → new

From the `feature/store-insights` change, every KPI has a plain name, a fixed snake_case **key**
(used in the history database, the dashboard data and the AI input) and a one-line "what this
means" tip (`tip:` in `backend/config/kpis.yaml`, shown as ⓘ on the dashboard). Keys are unique
across all departments; `%` is spelled `pct`.

Rows marked *(part)* are the hidden parts of a ratio: never shown, only used to compute it.

## Amazon

| Old name | New name | Key |
|---|---|---|
| Total Orders | Amazon orders | `amazon_orders` |
| Delivered % | Orders delivered % | `amazon_delivered_pct` |
| Cancelled Orders | Cancelled orders | `amazon_cancelled_orders` |
| RTO | Orders returned undelivered (was "Orders returned (RTO)" until Dec 2026) | `amazon_rto` |
| Delivered Value | Delivered order value | `amazon_delivered_value` |
| Delivered Orders *(part)* | Delivered orders | `amazon_delivered_orders` |

## Logistics

| Old name | New name | Key |
|---|---|---|
| Shipments | Shipments | `logistics_shipments` |
| Avg Delivery Days | Average delivery time | `logistics_delivery_days` |
| RTO % | Shipments returned % | `logistics_rto_pct` |
| Shipping Cost / Order | Shipping cost per shipment | `logistics_cost_per_shipment` |
| Shipping Cost / Order (Domestic) | Shipping cost per shipment (domestic) | `logistics_cost_per_shipment_domestic` |
| Shipping Cost / Order (International) | Shipping cost per shipment (international) | `logistics_cost_per_shipment_international` |
| Profit | Logistics profit | `logistics_profit` |
| RTO Shipments *(part)* | Returned shipments | `logistics_rto_shipments` |
| Shipping Cost *(part)* | Shipping cost | `logistics_shipping_cost` |
| Shipping Cost Domestic *(part)* | Shipping cost (domestic) | `logistics_shipping_cost_domestic` |
| Shipments Domestic *(part)* | Shipments (domestic) | `logistics_shipments_domestic` |
| Shipping Cost International *(part)* | Shipping cost (international) | `logistics_shipping_cost_international` |
| Shipments International *(part)* | Shipments (international) | `logistics_shipments_international` |

## Production Workflow

| Old name | New name | Key |
|---|---|---|
| Total Orders | Orders received | `production_orders` |
| Orders Completed | Jobs completed | `production_jobs_completed` |
| In Progress | Jobs in progress at month end (page: "on 30 Nov") | `production_jobs_in_progress` |
| Cancelled | Jobs cancelled | `production_jobs_cancelled` |
| Avg Turnaround | Average turnaround time | `production_turnaround_days` |
| Avg Order Delay | Average delay in placing orders | `production_order_delay_days` |
| Pending Matter Approvals | Card text awaiting approval | `production_matter_pending` |

## Store Sales

**Bills is now Orders** everywhere (dashboard, feedback, email, AI). The source is unchanged:
the `Total order count` measure. `verify.md` compares it with the Orders card on the report's
Over view page.

| Old name | New name | Key | Block |
|---|---|---|---|
| Gross Walk-ins | Walk-ins | `store_walkins` | Footfall & conversion |
| Converted Customers | Customers who ordered | `store_customers_ordered` | Footfall & conversion |
| Conversion Rate % | Conversion rate | `store_conversion_rate` | Footfall & conversion |
| Bills | Orders | `store_orders` | Footfall & conversion |
| Store Sales | Store sales (₹) | `store_sales` | Sales value |
| AOV | Average order value | `store_aov` | Sales value |
| Delivered % | WhatsApp messages delivered % | `store_wa_delivered_pct` | Follow-ups |
| Net Total Converted Value | Sales from WhatsApp campaigns | `store_wa_sales` | Follow-ups |
| POS to GMB conv% | Out of every 100 people who found us on Google, how many visited (was "Google listing → walk-in %" until Dec 2026) | `store_gmb_walkin_pct` | Google listing |
| Photographer's conversion | Photographer referrals converted | `store_photo_converted` | Follow-ups |
| Total Abandoned Carts | Abandoned online carts | `store_carts` | Follow-ups |

Removed from Store Sales:

| Old name | Why |
|---|---|
| Non Recorded Orders % | Replaced by the records-to-fix items (Orders missing from the billing system, Orders still to be added) |
| Visited % | The report no longer has the measure |
| Recovered % / Recovered Carts | Replaced by the cart outcomes (converted, awaiting reply, not interested, to be contacted) |
| Quantity Difference | Comes from the Quantity comparison page: row-level, never fetched |
| WhatsApp messages sent (Bitespeed) | Replaced by Bitespeed enquiries (totals) and Kwik Engage WhatsApp messages sent |
| Distinct Pincode Count | Comes from customer location rows: never fetched |

New in Store Sales:

| Name | Key | Block |
|---|---|---|
| Walk-ins who didn't order (measure `Non converted count`) | `store_walkins_not_ordered` | Footfall & conversion |
| Walk-ins not attended (measure `Non Interaction`) | `store_walkins_not_attended` | Footfall & conversion |
| Printing sales | `store_printing_sales` | Sales value |
| Other sales | `store_other_sales` | Sales value |
| Budget customers planned to spend (was "Customer budget" until Dec 2026) | `store_customer_budget` | Sales value |
| Budget won | `store_budget_won` | Sales value |
| Budget captured % | `store_budget_captured` | Sales value |
| Cards ordered (measure `Converted Quantity (Stw)`; was "Cards quantity ordered" from `Quantity db` until Dec 2026) | `store_cards_ordered` | Sales value |
| Cards on billed orders *(part: Quantity db, for the verify.md check)* | `store_cards_quantity_db` | |
| Times our Google listing was seen (was "Google profile count" until Dec 2026) | `store_gmb_profile_count` | Google listing |
| Visits from Google (was "Google listing walk-ins" until Dec 2026) | `store_gmb_walkins` | Google listing |
| Carts awaiting reply | `store_carts_awaiting` | Follow-ups |
| Carts – not interested | `store_carts_not_interested` | Follow-ups |
| Carts converted | `store_carts_converted` | Follow-ups |
| Carts to be contacted | `store_carts_to_contact` | Follow-ups |
| Sales from WhatsApp campaigns (billed orders) *(hidden: measure `Net Total Value db`, for the verify.md info check)* | `store_wa_sales_db` | |
| Banjara Hills orders missing from the billing system *(hidden: a Data to fix line for the Power BI team when above 0)* | `store_missing_banjara` | |
| WhatsApp messages sent (Kwik Engage) | `store_wa_sent` | Follow-ups |
| Customers who bought after a message | `store_wa_buyers` | Follow-ups |
| Photographer referrals | `store_photo_referrals` | Follow-ups |
| Photographer referral meetings held | `store_photo_meetings` | Follow-ups |
| Bitespeed enquiries | `store_bitespeed_enquiries` | Follow-ups |
| Orders missing from the billing system (was "Orders missing in POS" until Dec 2026; Alert report "Non recorded orders") | `store_orders_missing_in_pos` | Data housekeeping |
| Missing orders with reason given ("Reason updated") | `store_missing_with_reason` | Data housekeeping |
| Missing orders awaiting reason ("Reason pending") | `store_missing_awaiting_reason` | Data housekeeping |
| Orders still to be added ("orders to be added"; until Dec 2026 this key counted missing orders with a blank main reason) | `store_orders_to_add` | Data housekeeping |
| Cancelled orders ("Count of Cancelled"; replaces "Cancellations without reason", `store_cancellations_no_reason`) | `store_cancelled_orders` | Data housekeeping (information since Dec 2026: shown in the details, not under Data to fix) |
| Orders with wrong order ID | `store_wrong_order_ids` | Data housekeeping |
| Walk-ins with lead source missing (%) | `store_lead_source_missing` | Data housekeeping |
| Walk-ins with budget band blank (%) | `store_budget_band_blank` | Data housekeeping |
| Walk-ins with lead source missing *(part)* | `store_walkins_lead_missing` | |
| Walk-ins with budget band blank *(part)* | `store_walkins_budget_blank` | |

New tables (aggregates per group; shown on the dashboard, not judged):

| Table | Key | Block |
|---|---|---|
| Branches | `store_branches` | Branches |
| Staff | `store_staff` | Staff (names on the dashboard only, never sent to the AI) |
| Walk-ins by lead source | `store_lead_sources` | Where customers come from |
| Walk-ins by budget band | `store_budget_bands` | Where customers come from |
| Google listing by branch | `store_gmb_branches` | Google listing |
| Bitespeed enquiries by reason | `store_bitespeed_reasons` | Follow-ups |

## Customer Support

| Old name | New name | Key |
|---|---|---|
| Chats Attended | Chats answered | `support_chats` |
| Avg Response Time | Average reply time | `support_reply_minutes` |
| Conversion Rate | Chats that became orders % | `support_chat_conversion` |
| Net Conversion | Website sales (net) | `support_website_sales` |
| Cancelled Amount | Website cancellations (₹) | `support_website_cancelled` |
| Net pending amount | Website payments pending (₹) | `support_website_pending` |
| Conversion Rate % (spin wheel) | *removed*: the spin-wheel page and tables left the report in Dec 2026 | |
| Converted count (spin wheel) | *removed*: as above | |

## Sales Calls

| Old name | New name | Key |
|---|---|---|
| Total Calls | Calls | `calls_total` |
| Connected % | Calls answered % | `calls_answered_pct` |
| Missed Calls | Missed calls | `calls_missed` |
| Avg Call Duration | Average call length | `calls_avg_minutes` |
| Incoming Calls Attended *(part)* | Incoming calls answered | `calls_incoming_answered` |
| Outgoing Calls Attended *(part)* | Outgoing calls answered | `calls_outgoing_answered` |
| Unique Unknown Numbers | Calls from new numbers | `calls_new_numbers` |
| Converted Present in POS Count | New callers who ordered | `calls_new_callers_ordered` |
| Order Value from POS (Unknown) | Sales from new callers | `calls_new_callers_sales` |
| Callback % | Missed calls called back % | `calls_callback_pct` |
| Calls Responded *(part)* | Missed calls called back | `calls_responded` |

## Social Media Ads

| Old name | New name | Key |
|---|---|---|
| Ad Spend | Ad spend | `social_ad_spend` |
| Leads | Leads (messages) | `social_leads` |
| Cost per Lead | Cost per lead | `social_cost_per_lead` |
| CTR % | Ad click rate | `social_ctr` |
| Engagement rate | Engagement rate | `social_engagement` |
| Profile Visit Rate | Profile visit rate | `social_profile_visit_rate` |
| Paid reach | People reached by ads | `social_paid_reach` |
| Organic reach | People reached without ads | `social_organic_reach` |
| Influencers cost | Influencer spend | `social_influencer_spend` |

## HR

| Old name | New name | Key |
|---|---|---|
| Headcount | Active employees | `hr_headcount` |
| Attrition % | Staff leaving % | `hr_attrition` |
| Attendance % | Attendance % | `hr_attendance` |
| Retention % | Staff staying % | `hr_retention` |
| New Joiners | New joiners | `hr_new_joiners` |
| Early Resignations | Early resignations | `hr_early_resignations` |
| On Notice Period | Staff on notice | `hr_on_notice` |

## Headline numbers (dashboard and email, from `feature/simple-ui`)

`headline: true` in kpis.yaml (at most 5 per department) puts a number on the department card; the
rest go under "See details". A headline number may carry `action:` (why it matters / what to do),
shown when it is worse than the comparison month.

| Department | Headline numbers |
|---|---|
| Amazon | `amazon_orders`, `amazon_delivered_pct`, `amazon_cancelled_orders`, `amazon_delivered_value` |
| Logistics | `logistics_shipments`, `logistics_delivery_days`, `logistics_cost_per_shipment_domestic`, `logistics_profit` |
| Production Workflow | `production_orders`, `production_jobs_completed`, `production_jobs_cancelled`, `production_turnaround_days` |
| Store Sales | `store_walkins`, `store_conversion_rate`, `store_sales`, `store_aov`, `store_budget_captured` |
| Customer Support | `support_chats`, `support_reply_minutes`, `support_chat_conversion`, `support_website_sales` |
| Sales Calls | `calls_total`, `calls_answered_pct`, `calls_missed`, `calls_new_callers_sales` |
| Social Media Ads | `social_ad_spend`, `social_leads`, `social_cost_per_lead`, `social_paid_reach` |
| HR | `hr_headcount`, `hr_attrition`, `hr_new_joiners`, `hr_early_resignations` |

## Plain words on the page (from `feature/friendly-cards`, Dec 2026)

The page, the email and the PDF use no technical words (KPI, RTO, GMB, conv, Stw, db, POS, measure,
metric, baseline) outside the closed "How is this counted?" detail under each number;
`tests/test_friendly_cards.py` fails if one appears. Renamed:

| Was | Now |
|---|---|
| Store Sales (POS) (department) | Store Sales |
| Orders missing in POS | Orders missing from the billing system |
| Cards on POS orders | Cards on billed orders |
| Sales from WhatsApp campaigns (POS orders) | Sales from WhatsApp campaigns (billed orders) |
| Executive conv % (staff table tip) | Buying rate |
| "found in the POS" / "POS order value" (Sales Calls tips) | "found in the billing system" / "from the billing system" |
| ⚠ Not confirmed | ⚠ Not yet confirmed (the tooltip says who is asked) |
| Data housekeeping | Records to fix (block) / All data checks (list) |

New kpis.yaml fields:

| Field | For | Shown as |
|---|---|---|
| `why` | every headline number (required) | "💡 Why it matters" on the card |
| `meaning` | what the number counts; `{month}` is filled | the always-visible line under the number |
| `unit` | counts and shares: "walk-ins", "out of every 100 staff" | after the number, and in the comparison |
| `diff_up` / `diff_down` | the comparison in words, with `{diff}`: "{diff} slower" | "October: 6.3 days · almost 1 day faster" |
| `head_up` / `head_down` / `head_same` | the card's headline when the `say_*` text has no "Headline: …" part | the coloured headline |
| `fix_owner` / `fix_todo` | records to fix and notices (required): who fixes it and what to do (`{value}`) | "Store managers: add the 46 orders missing from the billing system (62 in October)." |
| `confirm_owner` / `confirm_question` | numbers not yet confirmed | "Waiting for the HR head to confirm (0 or 2 on notice)." |
