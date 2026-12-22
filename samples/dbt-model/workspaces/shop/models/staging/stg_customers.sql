select
    id as customer_id,
    name as customer_name,
    email,
    created_at as signed_up_at
from {{ source('shop', 'raw_customers') }}
