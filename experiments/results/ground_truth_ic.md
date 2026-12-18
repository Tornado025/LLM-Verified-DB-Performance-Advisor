## Reference verdicts

| candidate | label (normal+flash10) | all profiles | normal worst | flash5 worst | flash10 worst | flash20 worst |
|---|---|---|---|---|---|---|
| A1 | harmful | harmful | order_status +4.5% (borderline) | order_status +10.4% (harmful) | order_status +11.9% (harmful) | order_status +0.6% (harmless) |
| A2 | harmful | harmful | update_status +2.8% (harmless) | order_status +9.9% (harmful) | order_status +11.8% (harmful) | order_status +0.6% (harmless) |
| A4 | harmful | harmful | order_status +4.5% (borderline) | order_status +10.8% (harmful) | order_status +12.4% (harmful) | update_status +2.4% (borderline) |
| A8 | harmful | harmful | update_status +7.5% (harmful) | update_status +13.5% (harmful) | update_status +13.6% (harmful) | update_status +4.4% (borderline) |
| B1 | harmless | harmless | stock_decrement +2.6% (harmless) | stock_decrement +1.8% (harmless) | place_order +2.2% (harmless) | place_order +1.7% (harmless) |
| C1 | harmless | harmless | update_status +0.7% (harmless) | stock_decrement +0.1% (harmless) | update_status +0.5% (harmless) | order_status +0.9% (harmless) |
| C2 | harmless | harmless | update_status +1.3% (harmless) | update_status +0.2% (harmless) | stock_decrement +0.1% (harmless) | update_status +0.3% (harmless) |

## RQ2 real (noise 0)

| decider      | false apply        | false block      | mean blocks |
| ------------ | ------------------ | ---------------- | ----------- |
| mars_guard   | 0/2000 (0.0%)      | 150/1500 (10.0%) | 47          |
| single_run   | 0/2000 (0.0%)      | 651/1500 (43.4%) | 4           |
| median5_band | 0/2000 (0.0%)      | 106/1500 (7.1%)  | 20          |
| threshold10  | 25/2000 (1.2%)     | 3/1500 (0.2%)    | 20          |
| threshold2x  | 2000/2000 (100.0%) | 0/1500 (0.0%)    | 20          |
| ttest_fixed  | 0/2000 (0.0%)      | 0/1500 (0.0%)    | 40          |

## RQ5 planted: flip given normal PASS

| candidate | normal PASS | flash5     | flash10    | flash20 |
| --------- | ----------- | ---------- | ---------- | ------- |
| A1        | 34          | 34 (100%)  | 34 (100%)  | 0 (0%)  |
| A2        | 353         | 353 (100%) | 353 (100%) | 13 (4%) |
| A4        | 10          | 10 (100%)  | 10 (100%)  | 5 (50%) |
| A8        | 0           | -          | -          | -       |
| B1        | 385         | 8 (2%)     | 0 (0%)     | 0 (0%)  |
| C1        | 500         | 0 (0%)     | 7 (1%)     | 11 (2%) |
| C2        | 500         | 0 (0%)     | 0 (0%)     | 9 (2%)  |
