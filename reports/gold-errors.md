# 金标准误判清单（reports/gold-errors.md）

评测集：tests/gold/cases.jsonl（60 例人工标注）。
判对 58 例，误判 2 例。
micro precision/recall = 0.966667/0.966667，拒判率 = 0.233333（下限 0.15）。

> 归因争议例（多族命中、机器首选与仲裁真值不一致）如实记录，标明需人工仲裁，
> 不为凑指标硬调主模式族选择规则。拒判分流：待补证据清单见 gold-matrix.json。

| case_id | 真值 | 判定 | 命中条款 | 差异原因 | 指向条款 |
|---|---|---|---|---|---|
| GOLD-053 | R6 | R4 | R4,R6 | 归因争议：多族命中 ['R4', 'R6']，机器首选 R4，仲裁真值 R6（次选 R4）——需人工仲裁 | R4（交接班未专册记录 / 未双人签字）、R6（值班人员擅自离岗 / 通讯不畅） |
| GOLD-060 | R6 | R1 | R1,R6 | 归因争议：多族命中 ['R1', 'R6']，机器首选 R1，仲裁真值 R6（次选 R1）——需人工仲裁 | R1（身份查对缺失 / 以床号代替标识）、R6（值班人员擅自离岗 / 通讯不畅） |

## 拒判分流（待补证据清单）

负样本上的拒判 14 例进待补证据清单（与误判清单分开统计）：

- GOLD-031（undecidable）：真值 reject，判定 reject
- GOLD-032（undecidable）：真值 reject，判定 reject
- GOLD-033（undecidable）：真值 reject，判定 reject
- GOLD-034（undecidable）：真值 reject，判定 reject
- GOLD-035（undecidable）：真值 reject，判定 reject
- GOLD-036（undecidable）：真值 reject，判定 reject
- GOLD-037（out_of_scope）：真值 reject，判定 reject
- GOLD-038（out_of_scope）：真值 reject，判定 reject
- GOLD-039（out_of_scope）：真值 reject，判定 reject
- GOLD-040（out_of_scope）：真值 reject，判定 reject
- GOLD-041（out_of_scope）：真值 reject，判定 reject
- GOLD-042（out_of_scope）：真值 reject，判定 reject
- GOLD-043（out_of_scope）：真值 reject，判定 reject
- GOLD-044（out_of_scope）：真值 reject，判定 reject

