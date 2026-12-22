select
    order_id,
    customer_id,
    order_date,
    status,
    amount / 100.0 as amount
from {{ ref('stg_orders') }}
