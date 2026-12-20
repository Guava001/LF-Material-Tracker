import os
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

st.set_page_config(page_title="LF Material Tracker", page_icon="🏭", layout="wide")

DEFAULT_MATERIALS = [
    "C LIME", "Mixed Mat", "FeSi", "HC FeMn", "Mixed Mat", "MC FeMn",
    "C LIME", "LC FeCr", "FeP", "Fe V(80%)", "e Nb(Lumps)", "FE Ti(70%)"
]


def get_database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        try:
            url = st.secrets.get("database", {}).get("url")
        except Exception:
            url = None
    if not url:
        st.error("Database connection is not configured. Add DATABASE_URL to Streamlit Secrets.")
        st.stop()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


@st.cache_resource
def get_engine() -> Engine:
    return create_engine(get_database_url(), pool_pre_ping=True, pool_size=5, max_overflow=5)


engine = get_engine()


def init_db():
    statements = [
        """CREATE TABLE IF NOT EXISTS materials (
            id BIGSERIAL PRIMARY KEY,
            name TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            slot_type TEXT NOT NULL DEFAULT 'Spare'
        )""",
        """CREATE TABLE IF NOT EXISTS entries (
            id BIGSERIAL PRIMARY KEY,
            entry_date TEXT NOT NULL,
            furnace TEXT NOT NULL CHECK(furnace IN ('LF-1','LF-2')),
            heat_id TEXT NOT NULL,
            shift TEXT,
            operator TEXT,
            material_id BIGINT REFERENCES materials(id),
            material_name TEXT NOT NULL,
            quantity_kg DOUBLE PRECISION NOT NULL CHECK(quantity_kg > 0),
            addition TEXT,
            remarks TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE IF NOT EXISTS heat_sequences (
            furnace TEXT NOT NULL,
            heat_id TEXT NOT NULL,
            last_number BIGINT NOT NULL DEFAULT 0,
            PRIMARY KEY (furnace, heat_id)
        )""",
        """CREATE TABLE IF NOT EXISTS heat_register (
            furnace TEXT NOT NULL,
            heat_id TEXT NOT NULL,
            started_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (furnace, heat_id)
        )""",
        """CREATE TABLE IF NOT EXISTS batch_templates (
            id BIGSERIAL PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE IF NOT EXISTS batch_template_items (
            id BIGSERIAL PRIMARY KEY,
            batch_id BIGINT NOT NULL REFERENCES batch_templates(id) ON DELETE CASCADE,
            material_id BIGINT NOT NULL REFERENCES materials(id),
            quantity_kg DOUBLE PRECISION NOT NULL CHECK(quantity_kg > 0)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_entries_heat ON entries(furnace, heat_id)",
        "CREATE INDEX IF NOT EXISTS idx_entries_date ON entries(entry_date)",
    ]
    with engine.begin() as conn:
        for stmt in statements:
            conn.execute(text(stmt))
        count = conn.execute(text("SELECT COUNT(*) FROM materials")).scalar_one()
        if count == 0:
            conn.execute(
                text("INSERT INTO materials(name, active, slot_type) VALUES (:name, 1, 'Original')"),
                [{"name": name} for name in DEFAULT_MATERIALS],
            )


def load_materials(active_only=False):
    query = "SELECT * FROM materials"
    if active_only:
        query += " WHERE active=1"
    return pd.read_sql_query(query + " ORDER BY id", engine)


def load_entries():
    return pd.read_sql_query("SELECT * FROM entries ORDER BY entry_date DESC, id DESC", engine)


def preview_addition_number(furnace, heat_id):
    with engine.connect() as conn:
        count = conn.execute(
            text("SELECT last_number FROM heat_sequences WHERE furnace=:f AND heat_id=:h"),
            {"f": furnace, "h": heat_id}
        ).scalar()
    return int(count or 0) + 1


def next_heat_id(furnace):
    with engine.connect() as conn:
        latest = conn.execute(text("""
            SELECT MAX(heat_id::BIGINT)
            FROM (
                SELECT heat_id FROM entries WHERE furnace=:f AND heat_id ~ '^[0-9]+$'
                UNION ALL
                SELECT heat_id FROM heat_register WHERE furnace=:f AND heat_id ~ '^[0-9]+$'
            ) AS all_heat_ids
        """), {"f": furnace}).scalar()
    return str(int(latest) + 1) if latest is not None else ""


def current_shift():
    now = datetime.now(ZoneInfo("Asia/Kolkata")).time()
    if 6 <= now.hour < 14:
        return "A"
    if 14 <= now.hour < 22:
        return "B"
    return "C"


def ordinal(n):
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix} Addition"


def save_batch_entry(active_heat, material_rows, remarks):
    """Save all positive material quantities as one addition, atomically."""
    with engine.begin() as conn:
        number = conn.execute(text("""
            INSERT INTO heat_sequences(furnace, heat_id, last_number)
            VALUES (:f, :h, 1)
            ON CONFLICT (furnace, heat_id)
            DO UPDATE SET last_number = heat_sequences.last_number + 1
            RETURNING last_number
        """), {
            "f": active_heat["furnace"],
            "h": active_heat["heat_id"]
        }).scalar_one()

        for material_id, material_name, quantity in material_rows:
            conn.execute(text("""
                INSERT INTO entries
                (entry_date, furnace, heat_id, shift, operator, material_id,
                 material_name, quantity_kg, addition, remarks)
                VALUES (:entry_date, :furnace, :heat_id, :shift, :operator,
                        :material_id, :material_name, :quantity_kg, :addition, :remarks)
            """), {
                "entry_date": active_heat["date"],
                "furnace": active_heat["furnace"],
                "heat_id": active_heat["heat_id"],
                "shift": active_heat["shift"],
                "operator": active_heat["operator"],
                "material_id": material_id,
                "material_name": material_name,
                "quantity_kg": quantity,
                "addition": ordinal(number),
                "remarks": remarks,
            })
    return number


def load_batches():
    return pd.read_sql_query("SELECT * FROM batch_templates ORDER BY name", engine)


def load_batch_items(batch_id):
    query = text("""
        SELECT
            bti.material_id,
            m.name AS material_name,
            bti.quantity_kg
        FROM batch_template_items AS bti
        JOIN materials AS m
            ON m.id = bti.material_id
        WHERE bti.batch_id = :batch_id
        ORDER BY bti.id
    """)

    with engine.connect() as connection:
        return pd.read_sql_query(
            query,
            connection,
            params={"batch_id": batch_id}
        )


def save_batch_template(name, items, batch_id=None):
    with engine.begin() as conn:
        if batch_id is None:
            batch_id = conn.execute(
                text("INSERT INTO batch_templates(name) VALUES (:name) RETURNING id"),
                {"name": name}
            ).scalar_one()
        else:
            conn.execute(
                text("UPDATE batch_templates SET name=:name WHERE id=:id"),
                {"name": name, "id": batch_id}
            )
            conn.execute(
                text("DELETE FROM batch_template_items WHERE batch_id=:id"),
                {"id": batch_id}
            )

        for _, item in items.iterrows():
            quantity = float(item["quantity_kg"])
            if quantity > 0:
                conn.execute(text("""
                    INSERT INTO batch_template_items(batch_id, material_id, quantity_kg)
                    VALUES (:batch_id, :material_id, :quantity)
                """), {
                    "batch_id": batch_id,
                    "material_id": int(item["material_id"]),
                    "quantity": quantity
                })
    return batch_id


def delete_batch_template(batch_id):
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM batch_templates WHERE id=:id"),
            {"id": batch_id}
        )


def material_display_options(materials):
    """Unique labels are needed because the default material list has repeated names."""
    return {
        f"{row['name']} (material ID {int(row['id'])})": int(row["id"])
        for _, row in materials.iterrows()
    }


init_db()
st.title("🏭 Ladle Furnace Material Tracker")
st.caption("Heat-wise material consumption register | LF-1 and LF-2")
st.warning("Public-link mode: anyone who has this URL can view, add, change material settings, and delete records.")

entries = load_entries()
total_qty = float(entries["quantity_kg"].sum()) if not entries.empty else 0.0
heat_count = entries[["furnace", "heat_id"]].drop_duplicates().shape[0] if not entries.empty else 0
m1, m2, m3 = st.columns(3)
m1.metric("Total entries", f"{len(entries):,}")
m2.metric("Total consumption", f"{total_qty:,.2f} kg")
m3.metric("Total heats", f"{heat_count:,}")

tab_entry, tab_batches, tab_history, tab_reports, tab_materials = st.tabs([
    "➕ Add Material", "📦 Batch Library", "📋 Material History",
    "📊 Reports", "⚙️ Materials Setup"
])

with tab_entry:    
    st.subheader("Active heat")
    if "active_heat" not in st.session_state:
        st.session_state.active_heat = None
    active_heat = st.session_state.active_heat

    if active_heat is None:
        st.info("Start a heat by entering its details once. Heat ID is suggested automatically and can be edited.")
        furnace = st.selectbox("Ladle Furnace", ["LF-1", "LF-2"], key="start_furnace")
        suggested_heat_id = next_heat_id(furnace)
        with st.form("start_heat_form"):
            heat_id = st.text_input("Heat ID *", value=suggested_heat_id, placeholder="e.g. 2600145")
            c3, c4 = st.columns(2)
            heat_date = c3.date_input("Date", value=date.today())
            shift = c4.text_input(
                "Shift (automatic from plant time)",
                value=current_shift(),
                disabled=True
            )
            operator = st.text_input("Operator / Recorded by")
            start = st.form_submit_button("Start Heat", type="primary", use_container_width=True)
            if start:
                if not heat_id.strip():
                    st.error("Please enter a Heat ID.")
                else:
                    with engine.begin() as conn:
                        conn.execute(text("""
                            INSERT INTO heat_register(furnace, heat_id) VALUES (:f, :h)
                            ON CONFLICT (furnace, heat_id) DO NOTHING
                        """), {"f": furnace, "h": heat_id.strip()})
                    st.session_state.active_heat = {
                        "furnace": furnace,
                        "heat_id": heat_id.strip(),
                        "date": heat_date.isoformat(),
                        "shift": shift,
                        "operator": operator.strip()
                    }
                    st.rerun()
    else:
        a, b = st.columns([4, 1])
        with a:
            st.success(
                f"**{active_heat['furnace']}** · Heat **{active_heat['heat_id']}** · "
                f"{active_heat['date']} · Shift **{active_heat['shift']}** · "
                f"Operator: **{active_heat['operator'] or 'Not specified'}**"
            )
        with b:
            if st.button("End / Change Heat", use_container_width=True):
                st.session_state.active_heat = None
                st.rerun()

        st.divider()
        st.subheader("Material Addition")

        entry_mode = st.radio(
            "Choose material entry method",
            ["Manual Entry", "Use Saved Batch"],
            horizontal=True,
            key="material_entry_mode"
        )

        materials = load_materials(active_only=True)
        if materials.empty:
            st.warning("No active materials. Add or enable materials in Materials Setup.")
        else:
            selected_batch_id = None
            default_quantities = {}

            if entry_mode == "Use Saved Batch":
                batches = load_batches()
                if batches.empty:
                    st.warning("No saved batches. Create a batch in the Batch Library first.")
                else:
                    selected_batch_id = st.selectbox(
                        "Select saved batch",
                        batches["id"].tolist(),
                        format_func=lambda x: batches.loc[
                            batches["id"] == x, "name"
                        ].iloc[0],
                        key="selected_batch_for_heat"
                    )
                    template_items = load_batch_items(selected_batch_id)
                    default_quantities = dict(zip(
                        template_items["material_id"].astype(int),
                        template_items["quantity_kg"].astype(float)
                    ))
                    st.info(
                        "The selected batch quantities are filled into the material boxes below. "
                        "You can edit them or add quantities for other materials before submitting."
                    )
            else:
                st.info("Enter quantities manually. Leave unused materials at zero.")

            if entry_mode == "Manual Entry" or selected_batch_id is not None:
                number = preview_addition_number(
                    active_heat["furnace"], active_heat["heat_id"]
                )
                st.info(
                    f"All non-zero quantities submitted together will be recorded as "
                    f"**{ordinal(number)}**."
                )
                st.markdown("### Material quantities")

                material_quantities = {}
                records = materials.to_dict("records")
                columns_per_row = 3

                for start_idx in range(0, len(records), columns_per_row):
                    cols = st.columns(columns_per_row)
                    for col, material in zip(
                        cols, records[start_idx:start_idx + columns_per_row]
                    ):
                        material_id = int(material["id"])
                        material_name = str(material["name"])
                        default_qty = float(default_quantities.get(material_id, 0.0))
                        input_key = (
                            f"heat_qty_{active_heat['furnace']}_{active_heat['heat_id']}_"
                            f"{entry_mode}_{selected_batch_id or 'manual'}_{material_id}"
                        )
                        with col:
                            with st.container(border=True):
                                st.markdown(f"**{material_name}**")
                                quantity = st.number_input(
                                    "Quantity (kg)",
                                    min_value=0.0,
                                    value=default_qty,
                                    step=1.0,
                                    format="%.3f",
                                    key=input_key
                                )
                                material_quantities[material_id] = float(quantity)

                total_quantity = sum(material_quantities.values())
                st.metric("Total addition quantity", f"{total_quantity:,.3f} kg")
                remarks = st.text_input(
                    "Remarks for this addition (optional)",
                    key=f"remarks_{active_heat['furnace']}_{active_heat['heat_id']}"
                )

                if st.button(
                    "Save this Addition",
                    type="primary",
                    use_container_width=True
                ):
                    material_rows = []
                    for _, material in materials.iterrows():
                        material_id = int(material["id"])
                        quantity = material_quantities.get(material_id, 0.0)
                        if quantity > 0:
                            material_rows.append((
                                material_id,
                                str(material["name"]),
                                quantity
                            ))

                    if not material_rows:
                        st.error("Enter a quantity greater than zero for at least one material.")
                    else:
                        actual_number = save_batch_entry(
                            active_heat, material_rows, remarks.strip()
                        )
                        st.success(
                            f"Saved {len(material_rows)} material line(s) as "
                            f"{ordinal(actual_number)}."
                        )
                        st.rerun()

        st.divider()
        st.subheader("Entries recorded for this heat")
        current = load_entries()
        if not current.empty:
            current = current[
                (current["furnace"] == active_heat["furnace"]) &
                (current["heat_id"] == active_heat["heat_id"])
            ]
        if current.empty:
            st.caption("No material additions recorded for this heat yet.")
        else:
            st.dataframe(
                current[["material_name", "quantity_kg", "addition", "created_at"]].rename(
                    columns={
                        "material_name": "Material",
                        "quantity_kg": "Quantity (kg)",
                        "addition": "Addition number",
                        "created_at": "Saved at"
                    }
                ),
                use_container_width=True,
                hide_index=True
            )
            st.metric(
                "Total consumption for this heat",
                f"{current['quantity_kg'].sum():,.3f} kg"
            )
            # Zoom controls apply only to the Add Material tab
    if "entry_zoom" not in st.session_state:
        st.session_state.entry_zoom = 1.0

    zoom_col1, zoom_col2, zoom_col3, zoom_col4 = st.columns([1, 1, 1, 5])

    with zoom_col1:
        if st.button("➖ Zoom Out", key="entry_zoom_out", use_container_width=True):
            st.session_state.entry_zoom = max(
                0.70, round(st.session_state.entry_zoom - 0.10, 2)
            )
            st.rerun()

    with zoom_col2:
        if st.button("➕ Zoom In", key="entry_zoom_in", use_container_width=True):
            st.session_state.entry_zoom = min(
                1.30, round(st.session_state.entry_zoom + 0.10, 2)
            )
            st.rerun()

    with zoom_col3:
        if st.button("↺ Reset", key="entry_zoom_reset", use_container_width=True):
            st.session_state.entry_zoom = 1.0
            st.rerun()

    with zoom_col4:
        st.caption(f"Material Entry Zoom: {int(st.session_state.entry_zoom * 100)}%")

    st.markdown(
        f"""
        <style>
        .stTabs [data-baseweb="tab-panel"]:first-child {{
            zoom: {st.session_state.entry_zoom};
        }}
        </style>
        """,
        unsafe_allow_html=True
    )


with tab_batches:
    st.subheader("Reusable Batch Library")
    active_materials = load_materials(active_only=True)
    material_labels = material_display_options(active_materials)
    label_to_id = material_labels

    st.markdown("### Create a new batch")
    batch_name = st.text_input("Batch name", placeholder="Example: Preaddition", key="new_batch_name")

    blank_batch = pd.DataFrame({
        "material": pd.Series(dtype="str"),
        "quantity_kg": pd.Series(dtype="float")
    })
    new_batch_items = st.data_editor(
        blank_batch,
        num_rows="dynamic",
        use_container_width=True,
        key="new_batch_editor",
        column_config={
            "material": st.column_config.SelectboxColumn(
                "Material",
                options=list(material_labels.keys()),
                required=True
            ),
            "quantity_kg": st.column_config.NumberColumn(
                "Quantity (kg)",
                min_value=0.001,
                format="%.3f",
                required=True
            )
        }
    )

    if st.button("Save New Batch", type="primary", key="save_new_batch"):
        existing_names = load_batches()["name"].tolist()
        if not batch_name.strip():
            st.error("Enter a batch name.")
        elif new_batch_items.empty:
            st.error("Add at least one material.")
        elif batch_name.strip() in existing_names:
            st.error("A batch with this name already exists.")
        elif (
            new_batch_items["material"].isna().any()
            or new_batch_items["quantity_kg"].isna().any()
            or (new_batch_items["quantity_kg"] <= 0).any()
        ):
            st.error("Complete all material and quantity fields.")
        else:
            save_items = pd.DataFrame({
                "material_id": new_batch_items["material"].map(label_to_id),
                "quantity_kg": new_batch_items["quantity_kg"]
            })
            try:
                save_batch_template(batch_name.strip(), save_items)
                st.success("Batch created successfully.")
                st.rerun()
            except Exception as exc:
                st.error(f"Could not save batch: {exc}")

    st.divider()
    st.markdown("### Edit or delete existing batches")
    batches = load_batches()

    if batches.empty:
        st.info("No saved batches yet.")
    else:
        batch_choice = st.selectbox(
            "Select batch",
            batches["id"].tolist(),
            format_func=lambda x: batches.loc[
                batches["id"] == x, "name"
            ].iloc[0],
            key="edit_batch_choice"
        )
        selected_batch = batches[batches["id"] == batch_choice].iloc[0]
        edited_name = st.text_input(
            "Batch name",
            value=selected_batch["name"],
            key=f"batch_name_{batch_choice}"
        )

        existing_items = load_batch_items(batch_choice)
        existing_editor = existing_items.copy()
        existing_editor["material"] = existing_editor.apply(
            lambda row: next(
                (label for label, mid in label_to_id.items()
                 if mid == int(row["material_id"])),
                None
            ),
            axis=1
        )
        existing_editor = existing_editor[["material", "quantity_kg"]]

        edited_items = st.data_editor(
            existing_editor,
            num_rows="dynamic",
            use_container_width=True,
            key=f"edit_batch_{batch_choice}",
            column_config={
                "material": st.column_config.SelectboxColumn(
                    "Material",
                    options=list(material_labels.keys()),
                    required=True
                ),
                "quantity_kg": st.column_config.NumberColumn(
                    "Quantity (kg)",
                    min_value=0.001,
                    format="%.3f",
                    required=True
                )
            }
        )

        c1, c2 = st.columns(2)
        if c1.button("Save Batch Changes", type="primary", key=f"save_batch_{batch_choice}"):
            current_names = batches["name"].tolist()
            if not edited_name.strip():
                st.error("Batch name cannot be empty.")
            elif edited_items.empty:
                st.error("A batch must contain at least one material.")
            elif (
                edited_items["material"].isna().any()
                or edited_items["quantity_kg"].isna().any()
                or (edited_items["quantity_kg"] <= 0).any()
            ):
                st.error("Complete all material and quantity fields.")
            elif (
                edited_name.strip() in current_names
                and edited_name.strip() != selected_batch["name"]
            ):
                st.error("Another batch already has this name.")
            else:
                save_items = pd.DataFrame({
                    "material_id": edited_items["material"].map(label_to_id),
                    "quantity_kg": edited_items["quantity_kg"]
                })
                try:
                    save_batch_template(
                        edited_name.strip(), save_items, batch_choice
                    )
                    st.success("Batch updated.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not update batch: {exc}")

        if c2.button("Delete Batch", key=f"delete_batch_{batch_choice}"):
            delete_batch_template(batch_choice)
            st.success("Batch deleted.")
            st.rerun()


with tab_history:
    st.subheader("Consumption records")
    f1, f2, f3 = st.columns(3)
    lf_filter = f1.selectbox("Furnace", ["All", "LF-1", "LF-2"], key="hist_lf")
    heat_filter = f2.text_input("Search Heat ID", key="hist_heat")
    material_filter = f3.selectbox(
        "Material",
        ["All"] + sorted(entries["material_name"].dropna().unique().tolist())
        if not entries.empty else ["All"],
        key="hist_mat"
    )
    filtered = entries.copy()
    if lf_filter != "All":
        filtered = filtered[filtered["furnace"] == lf_filter]
    if heat_filter.strip():
        filtered = filtered[
            filtered["heat_id"].astype(str).str.contains(
                heat_filter.strip(), case=False, na=False
            )
        ]
    if material_filter != "All":
        filtered = filtered[filtered["material_name"] == material_filter]

    show_cols = [
        "entry_date", "furnace", "heat_id", "shift", "operator",
        "material_name", "quantity_kg", "addition", "remarks"
    ]
    st.dataframe(
        filtered[show_cols].rename(columns={
            "entry_date": "Date", "furnace": "LF", "heat_id": "Heat ID",
            "shift": "Shift", "operator": "Operator",
            "material_name": "Material", "quantity_kg": "Quantity (kg)",
            "addition": "Addition", "remarks": "Remarks"
        }),
        use_container_width=True,
        hide_index=True
    )
    st.download_button(
        "⬇️ Export filtered history CSV",
        filtered[show_cols].to_csv(index=False).encode("utf-8-sig"),
        file_name="LF_Material_History.csv",
        mime="text/csv"
    )
    if not filtered.empty:
        with st.expander("Delete an incorrect entry"):
            delete_id = st.selectbox(
                "Select entry ID to delete",
                filtered["id"].astype(int).tolist()
            )
            if st.button("Delete selected entry", type="secondary"):
                with engine.begin() as conn:
                    conn.execute(
                        text("DELETE FROM entries WHERE id=:id"),
                        {"id": int(delete_id)}
                    )
                st.success("Entry deleted.")
                st.rerun()


with tab_reports:
    st.subheader("Consumption reports")
    r1, r2, r3 = st.columns(3)
    report_lf = r1.selectbox("Furnace filter", ["Both", "LF-1", "LF-2"], key="report_lf")
    date_from = r2.date_input(
        "From date", value=date(date.today().year, 1, 1), key="date_from"
    )
    date_to = r3.date_input("To date", value=date.today(), key="date_to")
    report = entries.copy()
    if report_lf != "Both":
        report = report[report["furnace"] == report_lf]
    if not report.empty:
        report = report[
            (report["entry_date"] >= date_from.isoformat()) &
            (report["entry_date"] <= date_to.isoformat())
        ]
    if report.empty:
        st.info("No consumption records for the selected filters.")
    else:
        st.markdown("**Material-wise consumption**")
        pivot = report.pivot_table(
            index="material_name", columns="furnace",
            values="quantity_kg", aggfunc="sum", fill_value=0
        )
        for lf in ["LF-1", "LF-2"]:
            if lf not in pivot.columns:
                pivot[lf] = 0.0
        pivot = pivot[["LF-1", "LF-2"]]
        pivot["Total (kg)"] = pivot.sum(axis=1)
        st.dataframe(
            pivot.reset_index().rename(columns={"material_name": "Material"}),
            use_container_width=True,
            hide_index=True
        )
        st.markdown("**Heat-wise consumption**")
        heat_report = report.groupby(
            ["furnace", "heat_id"], as_index=False
        ).agg(
            Materials=("material_name", "nunique"),
            **{"Total consumption (kg)": ("quantity_kg", "sum")}
        ).sort_values(["furnace", "heat_id"])
        st.dataframe(heat_report, use_container_width=True, hide_index=True)
        st.download_button(
            "⬇️ Export report CSV",
            report.to_csv(index=False).encode("utf-8-sig"),
            file_name="LF_Consumption_Report.csv",
            mime="text/csv"
        )


with tab_materials:
    st.subheader("Material master list")
    st.caption("The original 12 HMI materials are preloaded. You can add spare materials for future use.")
    mats = load_materials()
    for _, mat in mats.iterrows():
        c1, c2, c3, c4 = st.columns([0.6, 3, 1, 1])
        c1.write(int(mat["id"]))
        c2.write(str(mat["name"]))
        c3.write("Active" if mat["active"] else "Disabled")
        if c4.button(
            "Disable" if mat["active"] else "Enable",
            key=f"toggle_{mat['id']}"
        ):
            with engine.begin() as conn:
                conn.execute(
                    text("UPDATE materials SET active=:active WHERE id=:id"),
                    {"active": 0 if mat["active"] else 1, "id": int(mat["id"])}
                )
            st.rerun()

    st.divider()
    st.markdown("**Add spare material**")
    with st.form("add_material_form"):
        new_name = st.text_input("New material name")
        add_submitted = st.form_submit_button("Add Material")
        if add_submitted:
            clean_name = new_name.strip()
            if not clean_name:
                st.error("Enter a material name.")
            elif any(m.lower() == clean_name.lower() for m in mats["name"].tolist()):
                st.error("A material with this name already exists.")
            else:
                with engine.begin() as conn:
                    conn.execute(
                        text("INSERT INTO materials(name, active, slot_type) VALUES (:name, 1, 'Spare')"),
                        {"name": clean_name}
                    )
                st.success(f"Added {clean_name}.")
                st.rerun()

st.divider()
st.caption("Online version: PostgreSQL database. Public-link access is enabled; anyone with the URL can use the app.")
