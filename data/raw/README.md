# Raw downloads

`uv run data` fills this folder: `<source>/<name>/<UTC time>.<ext>` with a `.meta.json` file beside it that records the
address, query, licence, retrieval time and SHA-256. The files are large and can be downloaded again, so git
ignores them. `data/processed/fetch_log.json` keeps the same record in git.
