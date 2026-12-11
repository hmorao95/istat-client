# Test fixtures: source and licence

The files in this folder are answers from the Istat SDMX web service
(IstatData, `https://esploradati.istat.it/SDMXWS/rest`), captured on
11 December 2026 and trimmed to keep the test suite small.

Source: Istat, Istituto Nazionale di Statistica, IstatData
(https://esploradati.istat.it/databrowser/). Licensed under Creative Commons
Attribution 4.0 International (CC BY 4.0,
https://creativecommons.org/licenses/by/4.0/), as Istat's legal notes state
for the content it publishes (https://www.istat.it/note-legali/). The files
were changed as listed below.

| File | Request | Changes |
|---|---|---|
| `dataflows_stubs.xml` | `dataflow/IT1/all/latest?detail=allstubs` | trimmed: 6 of the 5,081 dataflows |
| `structure_151_874.xml` | `availableconstraint/IT1,151_874,1.0/all/all/all?mode=available&references=all` | trimmed: `ORDER` annotations removed; the `EDITION` code list and its constraint values cut to 3 editions |
| `dataflow_151_874.xml` | none (adapted) | the dataflow element of `structure_151_874.xml` in its own message, standing in for `dataflow/IT1/151_874/latest` |
| `data_unemployment.csv` | `data/IT1,151_874,1.0/M.IT.UNEM_R.Y.9..?startPeriod=2026-08`, `Accept: application/vnd.sdmx.data+csv;version=1.0.0` | line endings only |
| `data_last2.csv` | `data/IT1,151_874,1.0/M.IT.UNEM_R.Y.9.Y15-74.2026M12G2?lastNObservations=2`, same `Accept` | line endings only |
| `csvfilewithlabels_header_only.csv` | `data/IT1,151_874,1.0/M.IT.UNEM_R.Y.9.Y15-74.2026M12G2?format=csvfilewithlabels&startPeriod=2026-01` | none (the answer is a header without rows) |
| `not_enough_keys.txt` | `data/IT1,151_874,1.0/M.IT.UNEM_R?lastNObservations=1` (HTTP 422) | none |
| `no_records.txt` | a key with an unknown edition (HTTP 404) | none |

The tests also change some of these texts in memory (a revised value, an
added observation, units filled in); those changes are not saved.

This project is not affiliated with or endorsed by Istat.
