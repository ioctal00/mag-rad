WITH incoming AS MATERIALIZED (
    SELECT k, v FROM h3_log_20261208.eu_q01_detail
    UNION ALL
    SELECT k, v FROM h3_log_20261208.us_q01_detail
)
SELECT k, sum(v) AS total FROM incoming GROUP BY k ORDER BY k;