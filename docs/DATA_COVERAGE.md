# Data coverage

How much history each number has in Power BI: the first month with data, how many months have data
and the gaps (months with no data after the first one). Taken from the run for November 2026
(fetched 26 Dec 2026, 25 months: Nov 2024 – Nov 2026). Every run prints the same table in its output
and writes it to `backend/output/coverage/<YYYY-MM>-coverage.md`.

What it changes on the dashboard:

- Under each department title: **"Data since May 2026 (7 months)"**. That is the first month the
  department's headline numbers have data, or all its numbers when no headline number has any.
- The context words fit the history. With only 1 month of data a number says **"First month of data"**,
  never "highest in N months". With fewer than 6 months it says **"Highest since May 2026"** /
  **"Lowest since …"**. With 6 or more it says **"Highest in 6 months"** / **"Lowest in 6 months"**.
  The written feedback, the email and the AI input follow the same rule.
- Rising / falling streaks only count months that have data.

Notes:

- *0 in every month before …*: a count that is 0 for months before its first real value. The source
  probably did not record it yet (for example, Google listing walk-ins before May 2026).
- *today's value only*: a snapshot (for example, Card text awaiting approval) is recorded only when
  the run is within 3 days of the month's end, so a later run has no month for it.
- Sales Calls (Callyzer) starts in Nov 2026, so every Sales Calls number is in its first month of data.

## By department (up to Nov 2026)

| Report | Department | Data since | Months |
|---|---|---|---:|
| Amazon order shipment details | Amazon | Jan 2026 | 11 |
| KOC Logistics | Logistics | Dec 2025 | 12 |
| KOC Work flow Dashboard | Production Workflow | May 2026 | 7 |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | May 2026 | 7 |
| KOC customer support | Customer Support | Apr 2026 | 8 |
| KOC Callyzer Analytics | Sales Calls | Nov 2026 | 1 |
| Social media ads report | Social Media Ads | Nov 2024 | 25 |
| HR Analytics Dashboard | HR | Oct 2025 | 14 |

## By number

| Report | Department | KPI | First month with data | Months with data | Gaps (no data) |
|---|---|---|---|---:|---|
| Amazon order shipment details | Amazon | Amazon orders | Jan 2026 | 11 | none |
| Amazon order shipment details | Amazon | Orders delivered % | Jan 2026 | 11 | none |
| Amazon order shipment details | Amazon | Cancelled orders | Jan 2026 | 10 | Jun 2026 |
| Amazon order shipment details | Amazon | Orders returned undelivered | Jan 2026 | 5 | Apr 2026, May 2026, Jun 2026 … (6 months) |
| Amazon order shipment details | Amazon | Delivered order value | Jan 2026 | 11 | none |
| KOC Logistics | Logistics | Shipments | Dec 2025 | 12 | none |
| KOC Logistics | Logistics | Average delivery time | Dec 2025 | 12 | none |
| KOC Logistics | Logistics | Shipments returned % | Jan 2026 | 6 | Feb 2026, May 2026, Jul 2026 … (5 months) |
| KOC Logistics | Logistics | Shipping cost per shipment | Dec 2025 | 12 | none |
| KOC Logistics | Logistics | Shipping cost per shipment (domestic) | Dec 2025 | 12 | none |
| KOC Logistics | Logistics | Shipping cost per shipment (international) | Dec 2025 | 12 | none |
| KOC Logistics | Logistics | Logistics profit | Dec 2025 | 12 | none |
| KOC Work flow Dashboard | Production Workflow | Orders received | May 2026 | 7 | none |
| KOC Work flow Dashboard | Production Workflow | Jobs completed | May 2026 | 7 | none |
| KOC Work flow Dashboard | Production Workflow | Jobs in progress at month end | May 2026 | 7 | none |
| KOC Work flow Dashboard | Production Workflow | Jobs cancelled | Jun 2026 | 6 | none |
| KOC Work flow Dashboard | Production Workflow | Average turnaround time | May 2026 | 7 | none |
| KOC Work flow Dashboard | Production Workflow | Average delay in placing orders | May 2026 | 7 | none |
| KOC Work flow Dashboard | Production Workflow | Card text awaiting approval | — | 0 | none (today's value only (recorded within 3 days of the month's end)) |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Walk-ins | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Customers who ordered | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Conversion rate | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Orders | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Walk-ins who didn't order | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Walk-ins not attended | Aug 2026 | 4 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Store sales (₹) | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Average order value | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Printing sales | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Other sales | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Customer budget | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Budget won | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Budget captured % | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Cards ordered | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Google profile count | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Google listing walk-ins | Nov 2024 | 25 | none (0 in every month before May 2026 (probably not recorded yet)) |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Google listing → walk-in % | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Abandoned online carts | — | 0 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Carts awaiting reply | — | 0 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Carts – not interested | — | 0 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Carts converted | — | 0 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Carts to be contacted | — | 0 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | WhatsApp messages sent | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | WhatsApp messages delivered % | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Customers who bought after a message | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Sales from WhatsApp campaigns | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Photographer referrals | Jul 2026 | 4 | Nov 2026 |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Photographer referral meetings held | Jul 2026 | 3 | Oct 2026, Nov 2026 |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Photographer referrals converted | Aug 2026 | 2 | Oct 2026, Nov 2026 |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Bitespeed enquiries | Jul 2026 | 5 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Orders missing in POS | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Missing orders with reason given | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Missing orders awaiting reason | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Orders still to be added | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Cancelled orders | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Orders with wrong order ID | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Walk-ins with lead source missing (%) | May 2026 | 7 | none |
| KOC POS Analytics Dashboard (Beta) | Store Sales (POS) | Walk-ins with budget band blank (%) | May 2026 | 7 | none |
| KOC customer support | Customer Support | Chats answered | Jul 2026 | 5 | none |
| KOC customer support | Customer Support | Average reply time | Jul 2026 | 5 | none |
| KOC customer support | Customer Support | Chats that became orders % | Jul 2026 | 5 | none |
| KOC customer support | Customer Support | Website sales (net) | Apr 2026 | 8 | none |
| KOC customer support | Customer Support | Website cancellations (₹) | Apr 2026 | 4 | Aug 2026, Sep 2026, Oct 2026, Nov 2026 |
| KOC customer support | Customer Support | Website payments pending (₹) | Apr 2026 | 7 | Nov 2026 |
| KOC Callyzer Analytics | Sales Calls | Calls | Nov 2026 | 1 | none |
| KOC Callyzer Analytics | Sales Calls | Calls answered % | Nov 2026 | 1 | none |
| KOC Callyzer Analytics | Sales Calls | Missed calls | Nov 2026 | 1 | none |
| KOC Callyzer Analytics | Sales Calls | Average call length | Nov 2026 | 1 | none |
| KOC Callyzer Analytics | Sales Calls | Calls from new numbers | Nov 2026 | 1 | none |
| KOC Callyzer Analytics | Sales Calls | New callers who ordered | Nov 2026 | 1 | none |
| KOC Callyzer Analytics | Sales Calls | Sales from new callers | Nov 2026 | 1 | none |
| KOC Callyzer Analytics | Sales Calls | Missed calls called back % | Nov 2026 | 1 | none |
| Social media ads report | Social Media Ads | Ad spend | Jan 2025 | 23 | none |
| Social media ads report | Social Media Ads | Leads (messages) | Nov 2024 | 24 | Dec 2024 |
| Social media ads report | Social Media Ads | Cost per lead | Jan 2025 | 23 | none |
| Social media ads report | Social Media Ads | Ad click rate | Nov 2024 | 25 | none |
| Social media ads report | Social Media Ads | Engagement rate | — | 0 | none |
| Social media ads report | Social Media Ads | Profile visit rate | Nov 2024 | 25 | none |
| Social media ads report | Social Media Ads | People reached by ads | Nov 2024 | 25 | none |
| Social media ads report | Social Media Ads | People reached without ads | Nov 2024 | 25 | none |
| Social media ads report | Social Media Ads | Influencer spend | Feb 2025 | 8 | Mar 2025, May 2025, Jun 2025 … (14 months) |
| HR Analytics Dashboard | HR | Active employees | Oct 2025 | 14 | none |
| HR Analytics Dashboard | HR | Staff leaving % | Oct 2025 | 14 | none |
| HR Analytics Dashboard | HR | Attendance % | — | 0 | none (no data source yet) |
| HR Analytics Dashboard | HR | Staff staying % | Oct 2025 | 14 | none |
| HR Analytics Dashboard | HR | New joiners | Oct 2025 | 14 | none |
| HR Analytics Dashboard | HR | Early resignations | Oct 2025 | 14 | none |
| HR Analytics Dashboard | HR | Staff on notice | Oct 2025 | 14 | none |
