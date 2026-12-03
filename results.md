# Results

All numbers come from the kit's own scorer (`python run.py`), with the default price sheet
unless stated. They were measured with the LLM off (no API key set), so LLM spend is ₹0.

## Money earned on the dev set: ₹48,600 out of ₹52,500 (92.6%)

| Outcome | Count | Price each | Money |
|---|---:|---:|---:|
| Correct match | 92 | +₹500 | +₹46,000 |
| Wrong match | 0 | −₹2,000 | ₹0 |
| Correct review (−₹100 + ₹300 bonus) | 13 | +₹200 | +₹2,600 |
| Wrong review | 0 | −₹100 | ₹0 |
| LLM cost | 0 calls | | ₹0 |
| **Total** | | | **₹48,600** |

The maximum possible is ₹52,500 (105 true matches × ₹500). The 13 payments sent to review
were all genuinely uncertain, and each review earned money. Run time: about 0.1 s.

## The same dev data under other price sheets

| Price sheet | Wrong match | Review | Score | Correct | Wrong | Reviews right |
|---|---:|---:|---:|---:|---:|---:|
| default | −₹2,000 | −₹100 | 92.6% | 92 | 0 | 13/13 |
| lenient | −₹1,000 | −₹50 | 95.7% | 96 | 0 | 9/9 |
| harsh | −₹5,000 | −₹300 | 85.7% | 90 | 0 | 0/0 |
| mixed | −₹5,000 | −₹50 | 89.0% | 82 | 0 | 23/23 |

The decision step reads the price sheet. When reviews are cheap, it reviews more; when they
are expensive, it reviews less. It made no wrong matches under any sheet.

## Hidden-test size: synthetic data at 19× (`tools/synth.py --scale 19 --seed 7`)

| Outcome | Count | Money |
|---|---:|---:|
| Correct match | 2,104 | +₹10,52,000 |
| Wrong match | 2 | −₹4,000 |
| Correct review | 296 | +₹59,200 |
| Wrong review | 17 | −₹1,700 |
| **Total** | | **₹11,05,500 of ₹12,38,000 (89.3%)** |

Run time: 4.1 s, against a 5-minute limit. At 38× it ran in about 26 s using about 500 MB.
This data is my own generator's, not Zamp's hidden data, so it is an estimate of the
hidden result, not the result itself.

## Quality checks

- All 28 unit tests pass.
- The LLM spend guard caps each run at $0.30, below the $0.50 limit. These measurements
  used no API key, so $0.00 of the $2.50 budget was spent.
