"""Step 1 - Fetch data from the 8 Power BI reports.

To build:
  auth.py      - login (Option A: dedicated user account via device code; Option B: service principal)
  client.py    - Power BI REST API calls (executeQueries with DAX against each dataset)
  discover.py  - list datasets and measures in the "Internal Reports" workspace
  fetch.py     - pull 13 months of values per KPI measure listed in kpis.yaml
"""
