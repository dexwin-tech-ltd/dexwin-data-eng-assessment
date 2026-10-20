
- Location:
- Status: observed | suspected | confirmed | fixed | deferred
- Evidence:
- Impact:
- Priority:
- Proposed solution:
- Verification:
- Implementation notes:

1.  
loaction: def transform_orders in transform.py
status: observed that missing timestamps were replaced by NaT

evidence : 
df["created_at"] = pd.NaT

impact: this will impact date filtering beacuse of the textual input in date field

Priority: high

Proposed solution:
lookup the missing timestamps from order_ts and drop once that do not exist beacuse no way of verifying when they occured

Verification: 
def transform_orders(raw: pd.DataFrame, fx: pd.DataFrame | None = None) -> pd.DataFrame:
    df = raw.copy()
    if "created_at" not in df.columns:
        df["created_at"] = _resolve_event_ts(df)
            df = df.drop(columns=["order_ts"], errors="ignore")

