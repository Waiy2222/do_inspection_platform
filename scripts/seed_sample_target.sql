-- 练习数据集：电商风格，故意留下几类典型的「有救 / 没救」场景
-- 用法：
--   psql -h 127.0.0.1 -U postgres -d sample_target -f scripts/seed_sample_target.sql
--
-- 规模：5 万用户 / 5 千商品 / 50 万订单 / 150 万订单明细（约 200 MB）
-- 索引：只建主键，故意让所有业务列裸奔 —— 这样各种慢查询才跑得出来。

DROP TABLE IF EXISTS order_items, orders, products, users CASCADE;

CREATE TABLE users (
    id         bigserial PRIMARY KEY,
    email      varchar(100) NOT NULL,
    name       varchar(50)  NOT NULL,
    city       varchar(50)  NOT NULL,
    created_at timestamptz  NOT NULL
);

CREATE TABLE products (
    id       bigserial PRIMARY KEY,
    name     varchar(100)  NOT NULL,
    category varchar(30)   NOT NULL,
    price    numeric(10,2) NOT NULL
);

CREATE TABLE orders (
    id           bigserial PRIMARY KEY,
    user_id      bigint       NOT NULL,
    status       varchar(20)  NOT NULL,
    created_at   timestamptz  NOT NULL,
    total_amount numeric(12,2) NOT NULL
);

CREATE TABLE order_items (
    id         bigserial PRIMARY KEY,
    order_id   bigint       NOT NULL,
    product_id bigint       NOT NULL,
    quantity   int          NOT NULL,
    unit_price numeric(10,2) NOT NULL
);

INSERT INTO users (email, name, city, created_at)
SELECT 'user' || i || '@example.com',
       '用户' || i,
       (ARRAY['北京','上海','广州','深圳','杭州','成都','武汉','西安'])[1 + (i % 8)],
       now() - (i % 730) * interval '1 day'
FROM generate_series(1, 50000) i;

INSERT INTO products (name, category, price)
SELECT '商品' || i,
       (ARRAY['电子','图书','服饰','食品','家居','运动'])[1 + (i % 6)],
       round((random() * 1000 + 10)::numeric, 2)
FROM generate_series(1, 5000) i;

INSERT INTO orders (user_id, status, created_at, total_amount)
SELECT 1 + floor(random() * 49999)::bigint,
       (ARRAY['paid','pending','shipped','cancelled'])[1 + floor(random() * 4)::int],
       now() - (random() * 365) * interval '1 day',
       round((random() * 5000 + 10)::numeric, 2)
FROM generate_series(1, 500000);

INSERT INTO order_items (order_id, product_id, quantity, unit_price)
SELECT 1 + floor(random() * 499999)::bigint,
       1 + floor(random() * 4999)::bigint,
       1 + floor(random() * 5)::int,
       round((random() * 1000 + 10)::numeric, 2)
FROM generate_series(1, 1500000);

ANALYZE;
