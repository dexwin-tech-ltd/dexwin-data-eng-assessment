# Issues discovered:

init.sql:
dim_customers;
    customer_id TEXT PRIMARY KEY, -- wrong datatype; should be INT
    email TEXT, -- Most TEXT dtypes should be VARCHAR(n) instead

fact_orders;
order_id TEXT, -- no Primary Key constraint
    customer_id TEXT, -- no Foreign Key constraint, should be INT or reference dim_customers(customer_id)
    product_id TEXT, -- INT instead of TEXT
    reporting_date DATE, --TIMESTAMPZ/DATETIME 
    amount NUMERIC,  -- check against negative amounts

daily_gmv;
    reporting_date DATE PRIMARY KEY, -- DATETIME/TIMESTAMPZ

rejected_rows;
    order_id TEXT, -- INT 




RAW PROFILE

customers.csv
customer_id    object
email          object
full_name      object
country        object
signup_at      object
dtype: object

wrong datatypes for customer_id, and signup_at


fx_rates
 0   rate_date  4 non-null      object 
 1   base_ccy   4 non-null      object 
 2   quote_ccy  4 non-null      object 
 3   rate       4 non-null      float64

 wrong dtypes for rate_date

 orders_2026_03_10
 #   Column       Non-Null Count  Dtype  
---  ------       --------------  -----  
 0   order_id     10 non-null     object 
 1   customer_id  10 non-null     object 
 2   product_id   10 non-null     object 
 3   created_at   9 non-null      object 
 4   amount       8 non-null      float64
 5   currency     10 non-null     object 
 6   qty          10 non-null     int64  
 7   status       10 non-null     object 

 wrong dtypes for customer_id,order_id, product_id, created_at
 null values in created_at and amount columns

 orders_2026_03_11

 #   Column       Non-Null Count  Dtype  
---  ------       --------------  -----  
 0   order_id     4 non-null      object 
 1   customer_id  4 non-null      object 
 2   product_id   4 non-null      object 
 3   order_ts     4 non-null      object 
 4   amount       4 non-null      float64
 5   currency     4 non-null      object 
 6   qty          4 non-null      int64  
 7   status       4 non-null      object 
 8   channel      4 non-null      object 

 wrong dtypes for order_id, customer_id, product_id and order_ts

 products.csv

  #   Column      Non-Null Count  Dtype 
---  ------      --------------  ----- 
 0   product_id  5 non-null      object
 1   sku         5 non-null      object
 2   name        5 non-null      object
 3   category    5 non-null      object

 wrong dtypes for product_id


 proposed fix for RAW data;
change to appropriate dtypes


