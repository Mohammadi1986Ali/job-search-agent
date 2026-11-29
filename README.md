# Job Search Agent

Local Netherlands graduate technology vacancy discovery MVP.

## Start
Run Docker Desktop, then:
```sh
docker compose up --build -d
```
Open http://localhost:8000. Manage companies, import CSV/XLSX, search all enabled companies, and inspect vacancies and coverage. CSV headers: name,industry,website_url,career_url,enabled. Provide official URLs; name-only discovery is not supported. Existing records are skipped during import.

Searches run four workers concurrently. Greenhouse, Lever and Ashby public board APIs and bounded HTML/JSON-LD discovery are supported. HTML results are always marked incomplete; no claim of exhaustive coverage. Dynamic sites, Workday, IND import, scheduled searches and live availability verification are not implemented. Classification uses title/location/description rules, not an LLM. Partial scans retain previous results. Only use publicly accessible websites and respect their access policies.

## Tests
```sh
docker compose run --rm api python -m pytest -q
```
Tests use SQLite; PostgreSQL integration and browser tests remain outstanding. Initial schema is created at startup.

## Stop
```sh
docker compose down
```
Do not use -v unless you intend to delete stored data. Local development only; API binds to localhost.
