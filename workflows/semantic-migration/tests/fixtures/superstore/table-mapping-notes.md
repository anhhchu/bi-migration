# Tableau Datasource Mapping Notes

The companion `table-mapping.yaml` maps the business-bearing relations from the 10 sample
workbooks to 22 physical Unity Catalog tables. Target grains and business keys were profiled
against `main`; every declared non-bitemporal key is unique.

## Intentional Exceptions

- `TOC & Annotations.Sheet1`, the three `Clipboard_*` sources, and `Menu.Menu` are workbook UI
  helpers without approved physical targets. They remain unmapped rather than being attached to
  unrelated business tables.
- `mock_daily_utilization.csv.patients` is absent from
  `tableau_hospital_er.daily_utilization`. The field is not approximated from
  `doctors_on_shift * patients_per_doctor` because the ratio is rounded. Patient totals should
  come from `tableau_hospital_er.er_visits`.
- The Hospital point-scaffold cross join and Snow Sports polygon fan-out are visualization
  relationships. Their tables are mapped, but the fan-out joins are not declared as metric-view
  fact relationships. The source TDSX files retain the original Tableau relationship metadata.

## Name Handling

The workflow now preserves source filenames such as `Finance Data.csv` during relation matching.
An optional `source.datasource` discriminator prevents generic names such as `Sheet1` from
matching a different Tableau datasource.
