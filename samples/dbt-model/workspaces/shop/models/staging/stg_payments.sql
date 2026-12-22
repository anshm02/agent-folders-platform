select
    id as payment_id,
    order_id,
    method as payment_method,
    status,
    amount
from {{ source('shop', 'raw_payments') }}
