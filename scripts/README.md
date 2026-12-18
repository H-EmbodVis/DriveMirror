# Maintenance scripts

- `extract_expected_tables.py --main FILE --appendix FILE --out FILE`: writes a JSON of expected table values from the LaTeX table sources, for `drivemirror results tables --check --expected FILE`. Keeps an existing `known_discrepancies` list.
- `render_prompts.py --data DIR [--out DIR] [--check] [--check-export DIR] [--deny-file FILE]`: regenerates `prompts/examples/`. `--check` exits 1 if an example is out of date; `--check-export` compares exported Harbor `instruction.md` files with the released prompts; `--deny-file` adds regexes that must not occur in any prompt.
