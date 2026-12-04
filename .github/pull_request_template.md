## What this changes

<!-- One topic per pull request. Link the issue it fixes, if any. -->

## Checklist

- [ ] `make test` (or `python -m pytest`) and `make lint` pass
- [ ] No provider data, credentials or tokens added (fixtures are synthetic)
- [ ] At most one provider folder under `src/seisgate/providers/` touched
- [ ] Docs updated; `python -m tools.export_openapi` and `python -m tools.gen_error_table` run if routes, models or errors changed
- [ ] A line under `Unreleased` in CHANGELOG.md for a user facing change
- [ ] ROADMAP.md ticked when this completes a roadmap item
