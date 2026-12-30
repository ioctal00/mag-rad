WITH incoming AS MATERIALIZED (
    SELECT k, v FROM h3_optb_log_eu_20261206.q01_partial
    UNION ALL
    SELECT k, v FROM h3_optb_log_us_20261206.q01_partial
)
SELECT k, sum(v) AS total FROM incoming GROUP BY k ORDER BY k;
