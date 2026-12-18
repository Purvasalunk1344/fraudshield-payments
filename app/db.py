from psycopg_pool import ConnectionPool

pool = ConnectionPool(
    "postgresql://pay:pay@localhost:5432/payments",
    min_size=2, max_size=10, open=True,
)