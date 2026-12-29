-- Пример поиска по коду. Запрос не выполняется.
SELECT client_id, market_id, date_open
FROM demo_accounts
WHERE client_id = 42
ORDER BY date_open;
