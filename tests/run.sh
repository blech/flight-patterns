#!/bin/sh
# Run the test suite with the scripts' dependencies.
cd "$(dirname "$0")/.." && exec uv run --quiet --python 3.13 --with pytest --with numpy --with pandas \
  --with 'pyarrow>=17' --with pyproj --with 'datashader>=0.16' --with pillow --with orjson --with jinja2 pytest -q tests "$@"
