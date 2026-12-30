WITH incoming AS MATERIALIZED (
    SELECT k, v FROM h3_log_20261208.eu_q05_partial
    UNION ALL
    SELECT k, v FROM h3_log_20261208.us_q05_partial
)
SELECT k, sum(v) AS total FROM incoming GROUP BY k ORDER BY k;