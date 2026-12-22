select
    id as order_id,
    customer_id,
    cast(ordered_at as date) as order_date,
    state as status,
    amount
from {{ source('shop', 'raw_orders') }}
