# birsot-map-data

Map data for the [Birsot](https://birsot.com) app's **What's nearby** distances (nearest road, power line, gas pipe, water, village, town, school, clinic and shop).

A GitHub Actions job runs once a month. It downloads [OpenStreetMap](https://www.openstreetmap.org) extracts from [Geofabrik](https://download.geofabrik.de) for the regions in `regions.txt`, keeps only the features listed above (`build.py`), splits them into small map squares and publishes them with GitHub Pages:

- `index.json`: build date, the regions covered and the list of squares
- `f/X_Y.json`: 0.05° squares with every public road
- `c/X_Y.json`: 0.25° squares with main roads, power lines, gas pipes and water
- `p/X_Y.json`: 1° squares with villages, towns, schools, clinics and shops

To add a country, add its Geofabrik path to `regions.txt`.

## Licence

Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), available under the [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/). The data published here is a derived database and is released under the same licence. The build script is released under the MIT licence.
