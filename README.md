# LF Material Tracker — Online PostgreSQL edition

## Files
- `app.py`: Streamlit application connected to PostgreSQL.
- `requirements.txt`: Python dependencies.

## Important public-access warning
This edition intentionally has no login because the owner selected link-only access. Anyone with the URL can view records, add records, change the material master, and delete entries. Do not use it for confidential or safety-critical production records without adding authentication and role permissions.

## Deploy
1. Create a PostgreSQL database (for example, a Supabase project).
2. Copy its PostgreSQL connection string. Use the transaction/pooler connection string if the provider recommends it for hosted apps.
3. Push `app.py` and `requirements.txt` to a GitHub repository.
4. Deploy the repository on Streamlit Community Cloud, entrypoint `app.py`.
5. In Streamlit app settings → Secrets, add:

```toml
[database]
url = "postgresql://USER:PASSWORD@HOST:5432/postgres?sslmode=require"
```

6. Reboot the app. On first run it creates a fresh database schema and loads the 12 default materials. No existing SQLite data is imported, per the requested fresh start.

## Database and sequence behavior
- Data is stored in PostgreSQL, not the Streamlit app filesystem.
- Per-heat addition numbering is allocated atomically in PostgreSQL to avoid duplicate sequence numbers when operators save at nearly the same time.
- Streamlit session state keeps each browser's active heat separate.

## Backups
The free Supabase tier does not include automatic downloadable backups. Export the History CSV regularly and keep copies outside the app. For plant production records, use a paid database plan or a company-managed PostgreSQL server with automated backups and recovery testing.
