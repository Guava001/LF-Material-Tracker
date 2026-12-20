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
    if not url and "database" in st.secrets:
        url = st.secrets["database"].get("url")
    if not url:
        st.error("Database connection is not configured. Add DATABASE_URL to Streamlit Secrets.")
        st.stop()
    # Supabase commonly supplies postgres://; SQLAlchemy expects postgresql://.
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
        count = conn.execute(text("SELECT last_number FROM heat_sequences WHERE furnace=:f AND heat_id=:h"),
                             {"f": furnace, "h": heat_id}).scalar()
    return int(count or 0) + 1


def next_heat_id(furnace):
    """Suggest the next numeric heat ID for the selected furnace; operator can edit it."""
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
    # Plant shift schedule uses Indian local time, independent of cloud-server timezone.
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
    """Save all positive material quantities in one batch under one addition number."""

    
def load_batches():
    return pd.read_sql_query(
        "SELECT * FROM batch_templates ORDER BY name",
        engine
    )


def load_batch_items(batch_id):
    return pd.read_sql_query("""
        SELECT bti.material_id, m.name AS material_name,
               bti.quantity_kg
        FROM batch_template_items bti
        JOIN materials m ON m.id = bti.material_id
        WHERE bti.batch_id = :batch_id
        ORDER BY bti.id
    """, engine, params={"batch_id": batch_id})


def save_batch_template(name, items, batch_id=None):
    with engine.begin() as conn:
        if batch_id is None:
            batch_id = conn.execute(
                text("""
                    INSERT INTO batch_templates(name)
                    VALUES (:name)
                    RETURNING id
                """),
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
            if float(item["quantity_kg"]) > 0:
                material_id = int(
                    item["material_id"]
                )
                conn.execute(
                    text("""
                        INSERT INTO batch_template_items
                        (batch_id, material_id, quantity_kg)
                        VALUES (:batch_id, :material_id, :quantity)
                    """),
                    {
                        "batch_id": batch_id,
                        "material_id": material_id,
                        "quantity": float(item["quantity_kg"])
                    }
                )

    return batch_id


def delete_batch_template(batch_id):
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM batch_templates WHERE id=:id"),
            {"id": batch_id}
        )


def apply_batch_to_heat(active_heat, items):
    with engine.begin() as conn:
        number = conn.execute(text("""
            INSERT INTO heat_sequences(furnace, heat_id, last_number)
            VALUES (:f, :h, 1)
            ON CONFLICT (furnace, heat_id)
            DO UPDATE SET last_number =
                heat_sequences.last_number + 1
            RETURNING last_number
        """), {
            "f": active_heat["furnace"],
            "h": active_heat["heat_id"]
        }).scalar_one()

        for _, item in items.iterrows():
            material_id = int(item["material_id"])
            quantity = float(item["quantity_kg"])

            if quantity <= 0:
                continue

            material_name = conn.execute(
                text("SELECT name FROM materials WHERE id=:id"),
                {"id": material_id}
            ).scalar_one()

            conn.execute(text("""
                INSERT INTO entries
                (entry_date, furnace, heat_id, shift, operator,
                 material_id, material_name, quantity_kg,
                 addition, remarks)
                VALUES
                (:date, :furnace, :heat_id, :shift, :operator,
                 :material_id, :material_name, :quantity,
                 :addition, :remarks)
            """), {
                "date": active_heat["date"],
                "furnace": active_heat["furnace"],
                "heat_id": active_heat["heat_id"],
                "shift": active_heat["shift"],
                "operator": active_heat["operator"],
                "material_id": material_id,
                "material_name": material_name,
                "quantity": quantity,
                "addition": ordinal(number),
                "remarks": "Applied from batch template"
            })

    return number

    with engine.begin() as conn:
        number = conn.execute(text("""
            INSERT INTO heat_sequences(furnace, heat_id, last_number)
            VALUES (:f, :h, 1)
            ON CONFLICT (furnace, heat_id)
            DO UPDATE SET last_number = heat_sequences.last_number + 1
            RETURNING last_number
        """), {"f": active_heat["furnace"], "h": active_heat["heat_id"]}).scalar_one()
        for material_id, material_name, quantity in material_rows:
            conn.execute(text("""
                INSERT INTO entries
                (entry_date, furnace, heat_id, shift, operator, material_id,
                 material_name, quantity_kg, addition, remarks)
                VALUES (:entry_date, :furnace, :heat_id, :shift, :operator, :material_id,
                        :material_name, :quantity_kg, :addition, :remarks)
            """), {
                "entry_date": active_heat["date"], "furnace": active_heat["furnace"],
                "heat_id": active_heat["heat_id"], "shift": active_heat["shift"],
                "operator": active_heat["operator"], "material_id": material_id,
                "material_name": material_name, "quantity_kg": quantity,
                "addition": ordinal(number), "remarks": remarks,
            })
    return number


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

tab_entry, tab_batches, tab_history, tab_reports, tab_materials = st.tabs(
    ["➕ Add Material", "📦 Batch Library",
     "📋 Material History", "📊 Reports", "⚙️ Materials Setup"]
)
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
            detected_shift = current_shift()
            shift = c4.text_input("Shift (automatic from plant time)", value=detected_shift, disabled=True)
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
                    st.session_state.active_heat = {"furnace": furnace, "heat_id": heat_id.strip(),
                                                    "date": heat_date.isoformat(), "shift": shift,
                                                    "operator": operator.strip()}
                    st.rerun()
    else:
        a, b = st.columns([4, 1])
        with a:
            st.success(f"**{active_heat['furnace']}** · Heat **{active_heat['heat_id']}** · {active_heat['date']} · Shift **{active_heat['shift']}** · Operator: **{active_heat['operator'] or 'Not specified'}**")
        with b:
            if st.button("End / Change Heat", use_container_width=True):
                st.session_state.active_heat = None
                st.rerun()

        
        # st.subheader("Prepare a Draft Batch")
        # st.caption(
        #     "Add materials to the draft, edit their quantities or remove them. "
        #     "Nothing is recorded in the database until you submit the batch."
        # )

        # # Keep separate drafts for each furnace and heat.
        # draft_key = f"{active_heat['furnace']}:{active_heat['heat_id']}"

        # if "draft_batches" not in st.session_state:
        #     st.session_state.draft_batches = {}

        # if "draft_line_counter" not in st.session_state:
        #     st.session_state.draft_line_counter = 0

        # draft = st.session_state.draft_batches.setdefault(draft_key, [])

        # materials = load_materials(active_only=True)

        # if materials.empty:
        #     st.warning("No active materials. Add or enable materials in Materials Setup.")
        # else:
        #     # Show the addition number that will be assigned on submission.
        #     number = preview_addition_number(
        #         active_heat["furnace"], active_heat["heat_id"]
        #     )
        #     st.info(f"Next batch will be recorded as **{ordinal(number)}**.")

        #     # Select material and quantity to add to the draft.
        #     st.markdown("### Add material to draft")

        #     material_names = materials["name"].tolist()
        #     selected_name = st.selectbox(
        #         "Select material",
        #         material_names,
        #         key=f"draft_material_{draft_key}"
        #     )

        #     new_quantity = st.number_input(
        #         "Quantity (kg)",
        #         min_value=0.0,
        #         step=1.0,
        #         format="%.3f",
        #         key=f"draft_new_quantity_{draft_key}"
        #     )

        #     if st.button("➕ Add to Draft Batch", type="secondary"):
        #         if new_quantity <= 0:
        #             st.error("Enter a quantity greater than zero.")
        #         else:
        #             selected_row = materials[
        #                 materials["name"] == selected_name
        #             ].iloc[0]

        #             st.session_state.draft_line_counter += 1

        #             draft.append({
        #                 "line_id": st.session_state.draft_line_counter,
        #                 "material_id": int(selected_row["id"]),
        #                 "material_name": str(selected_row["name"]),
        #                 "quantity": float(new_quantity)
        #             })

        #             st.rerun()

        #     st.divider()

        #     # Display draft lines with editable quantities and delete buttons.
        #     st.markdown("### Pending Batch")

        #     if not draft:
        #         st.info("No materials added to this draft yet.")
        #     else:
        #         for item in draft:
        #             line_id = item["line_id"]
        #             qty_key = f"draft_edit_qty_{draft_key}_{line_id}"

        #             if qty_key not in st.session_state:
        #                 st.session_state[qty_key] = float(item["quantity"])

        #             c1, c2, c3 = st.columns([3, 2, 1])

        #             c1.write(f"**{item['material_name']}**")

        #             c2.number_input(
        #                 "Quantity (kg)",
        #                 min_value=0.0,
        #                 step=1.0,
        #                 format="%.3f",
        #                 key=qty_key
        #             )

        #             if c3.button(
        #                 "🗑️ Delete",
        #                 key=f"draft_delete_{draft_key}_{line_id}"
        #             ):
        #                 draft[:] = [
        #                     x for x in draft if x["line_id"] != line_id
        #                 ]
        #                 st.rerun()

                # st.divider()

                # # Optional remarks for the complete batch.
                # remarks = st.text_input(
                #     "Remarks for this batch (optional)",
                #     key=f"draft_remarks_{draft_key}"
                # )

                # # Submit all draft lines together.
                # if st.button(
                #     "✅ Submit Batch",
                #     type="primary",
                #     use_container_width=True,
                #     disabled=not draft
                # ):
                #     material_rows = []

                #     for item in draft:
                #         qty_key = (
                #             f"draft_edit_qty_{draft_key}_{item['line_id']}"
                #         )
                #         quantity = float(st.session_state[qty_key])

                #         if quantity > 0:
                #             material_rows.append((
                #                 item["material_id"],
                #                 item["material_name"],
                #                 quantity
                #             ))

                #     if not material_rows:
                #         st.error(
                #             "At least one material must have a quantity greater than zero."
                #         )
                #     else:
                #         actual_number = save_batch_entry(
                #             active_heat,
                #             material_rows,
                #             remarks.strip()
                #         )

                #         # Clear this draft only after successful database save.
                #         st.session_state.draft_batches[draft_key] = []

                #         st.success(
                #             f"Batch submitted successfully with "
                #             f"{len(material_rows)} material line(s) as "
                #             f"{ordinal(actual_number)}."
                #         )
                #         st.rerun()

                # # Allow the operator to discard the entire draft.
                # if st.button("Discard Entire Draft", type="secondary"):
                #     st.session_state.draft_batches[draft_key] = []
                #     st.rerun()


        
        st.subheader("Apply a Saved Batch")

        batches = load_batches()

        if batches.empty:
            st.warning(
                "No saved batches. Create batches in the Batch Library first."
            )
        else:
            batch_choice = st.selectbox(
                "Select batch to apply",
                batches["id"].tolist(),
                format_func=lambda x: batches.loc[
                    batches["id"] == x, "name"
                ].iloc[0],
                key="apply_batch_choice"
            )

            batch_items = load_batch_items(batch_choice)

            if not batch_items.empty:
                st.markdown("### Batch quantities")

                st.caption(
                    "You can change any quantity before applying this batch. "
                    "These changes affect this heat only, not the saved template."
                )

                adjusted_items = st.data_editor(
                    batch_items[["material_id", "material_name", "quantity_kg"]],
                    disabled=["material_id", "material_name"],
                    use_container_width=True,
                    key=f"apply_batch_editor_{active_heat['furnace']}_{active_heat['heat_id']}_{batch_choice}",
                    column_config={
                        "quantity_kg": st.column_config.NumberColumn(
                            "Quantity (kg)",
                            min_value=0.0,
                            format="%.3f"
                        )
                    }
                )

                total_batch = adjusted_items["quantity_kg"].sum()
                st.metric("Total batch quantity", f"{total_batch:,.3f} kg")

                if st.button(
                    "Apply Entire Batch to Current Heat",
                    type="primary",
                    use_container_width=True
                ):
                    if (
                        adjusted_items.empty
                        or adjusted_items["quantity_kg"].isna().any()
                        or (adjusted_items["quantity_kg"] < 0).any()
                        or adjusted_items["quantity_kg"].sum() <= 0
                    ):
                        st.error("Enter valid positive batch quantities.")
                    else:
                        actual_number = apply_batch_to_heat(
                            active_heat,
                            adjusted_items
                        )

                        st.success(
                            f"Batch applied successfully as "
                            f"{ordinal(actual_number)}."
                        )
                        st.rerun()

# SSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSS
        st.subheader("Enter material quantities for this addition")
        st.caption("Enter quantities for every material used in this batch. Leave unused materials at 0. All entered materials will be saved under the same addition number.")
        materials = load_materials(active_only=True)
        if materials.empty:
            st.warning("No active materials. Add or enable materials in Materials Setup.")
        else:
            number = preview_addition_number(active_heat["furnace"], active_heat["heat_id"])
            st.info(f"All quantities submitted together will be recorded as **{ordinal(number)}**.")
            with st.form("batch_quantity_form", clear_on_submit=True):
                for start_idx in range(0, len(materials), 3):
                    row = materials.iloc[start_idx:start_idx + 3]
                    cols = st.columns(3)
                    for col, (_, material) in zip(cols, row.iterrows()):
                        mid = int(material["id"])
                        with col:
                            st.markdown(f"**{material['name']}**")
                            st.number_input(
                                "Quantity (kg)", min_value=0.0, value=0.0, step=1.0,
                                format="%.3f", key=f"batch_qty_{mid}"
                            )
                remarks = st.text_input("Remarks for this addition (optional)")
                save_batch = st.form_submit_button("Save this Addition", type="primary", use_container_width=True)
                if save_batch:
                    material_rows = []
                    for _, material in materials.iterrows():
                        mid = int(material["id"])
                        qty = float(st.session_state.get(f"batch_qty_{mid}", 0.0))
                        if qty > 0:
                            material_rows.append((mid, str(material["name"]), qty))
                    if not material_rows:
                        st.error("Enter a quantity greater than zero for at least one material.")
                    else:
                        actual_number = save_batch_entry(active_heat, material_rows, remarks.strip())
                        st.success(f"Saved {len(material_rows)} material line(s) as {ordinal(actual_number)}.")
                        st.rerun()
# SSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSSS
        st.divider()
        st.subheader("Entries recorded for this heat")
        current = load_entries()
        if not current.empty:
            current = current[(current["furnace"] == active_heat["furnace"]) & (current["heat_id"] == active_heat["heat_id"])]
        if current.empty:
            st.caption("No material additions recorded for this heat yet.")
        else:
            st.dataframe(current[["material_name", "quantity_kg", "addition", "created_at"]].rename(columns={
                "material_name": "Material", "quantity_kg": "Quantity (kg)", "addition": "Addition number", "created_at": "Saved at"}),
                use_container_width=True, hide_index=True)
            st.metric("Total consumption for this heat", f"{current['quantity_kg'].sum():,.3f} kg")


with tab_batches:
    st.subheader("Reusable Batch Library")

    active_materials = load_materials(active_only=True)
    material_options = dict(
        zip(active_materials["name"], active_materials["id"])
    )

    st.markdown("### Create a new batch")

    batch_name = st.text_input(
        "Batch name",
        placeholder="Example: Preaddition"
    )

    new_batch_items = pd.DataFrame(
        columns=["material_name", "quantity_kg"]
    )

    new_batch_items = st.data_editor(
        new_batch_items,
        num_rows="dynamic",
        use_container_width=True,
        key="new_batch_editor",
        column_config={
            "material_name": st.column_config.SelectboxColumn(
                "Material",
                options=list(material_options.keys()),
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

    if st.button("Save New Batch", type="primary"):
        if not batch_name.strip():
            st.error("Enter a batch name.")
        elif new_batch_items.empty:
            st.error("Add at least one material.")
        elif batch_name.strip() in load_batches()["name"].tolist():
            st.error("A batch with this name already exists.")
        elif (
            new_batch_items["material_name"].isna().any()
            or new_batch_items["quantity_kg"].isna().any()
            or (new_batch_items["quantity_kg"] <= 0).any()
        ):
            st.error("Complete all material and quantity fields.")
        else:
            save_items = new_batch_items.copy()
            save_items["material_id"] = save_items[
                "material_name"
            ].map(material_options)

            save_batch_template(
                batch_name.strip(),
                save_items
            )

            st.success("Batch created successfully.")
            st.rerun()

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

        selected_batch = batches[
            batches["id"] == batch_choice
        ].iloc[0]

        st.write(f"Editing: **{selected_batch['name']}**")

        edited_name = st.text_input(
            "Batch name",
            value=selected_batch["name"],
            key=f"batch_name_{batch_choice}"
        )

        existing_items = load_batch_items(batch_choice)

        editor_items = existing_items[
            ["material_name", "quantity_kg"]
        ].copy()

        edited_items = st.data_editor(
            editor_items,
            num_rows="dynamic",
            use_container_width=True,
            key=f"edit_batch_{batch_choice}",
            column_config={
                "material_name": st.column_config.SelectboxColumn(
                    "Material",
                    options=list(material_options.keys()),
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

        if c1.button("Save Batch Changes", type="primary"):
            if not edited_name.strip():
                st.error("Batch name cannot be empty.")
            elif edited_items.empty:
                st.error("A batch must contain at least one material.")
            elif (
                edited_items["material_name"].isna().any()
                or edited_items["quantity_kg"].isna().any()
                or (edited_items["quantity_kg"] <= 0).any()
            ):
                st.error("Complete all material and quantity fields.")
            elif (
                edited_name.strip() in batches["name"].tolist()
                and edited_name.strip() != selected_batch["name"]
            ):
                st.error("Another batch already has this name.")
            else:
                save_items = edited_items.copy()
                save_items["material_id"] = save_items[
                    "material_name"
                ].map(material_options)

                save_batch_template(
                    edited_name.strip(),
                    save_items,
                    batch_choice
                )

                st.success("Batch updated.")
                st.rerun()

        if c2.button("Delete Batch"):
            delete_batch_template(batch_choice)
            st.success("Batch deleted.")
            st.rerun()


with tab_history:
    st.subheader("Consumption records")
    f1, f2, f3 = st.columns(3)
    lf_filter = f1.selectbox("Furnace", ["All", "LF-1", "LF-2"], key="hist_lf")
    heat_filter = f2.text_input("Search Heat ID", key="hist_heat")
    material_filter = f3.selectbox("Material", ["All"] + sorted(entries["material_name"].dropna().unique().tolist()) if not entries.empty else ["All"], key="hist_mat")
    filtered = entries.copy()
    if lf_filter != "All": filtered = filtered[filtered["furnace"] == lf_filter]
    if heat_filter.strip(): filtered = filtered[filtered["heat_id"].astype(str).str.contains(heat_filter.strip(), case=False)]
    if material_filter != "All": filtered = filtered[filtered["material_name"] == material_filter]
    show_cols = ["entry_date", "furnace", "heat_id", "shift", "operator", "material_name", "quantity_kg", "addition", "remarks"]
    st.dataframe(filtered[show_cols].rename(columns={"entry_date":"Date", "furnace":"LF", "heat_id":"Heat ID", "shift":"Shift", "operator":"Operator", "material_name":"Material", "quantity_kg":"Quantity (kg)", "addition":"Addition", "remarks":"Remarks"}), use_container_width=True, hide_index=True)
    st.download_button("⬇️ Export filtered history CSV", filtered[show_cols].to_csv(index=False).encode("utf-8-sig"), file_name="LF_Material_History.csv", mime="text/csv")
    if not filtered.empty:
        with st.expander("Delete an incorrect entry"):
            delete_id = st.selectbox("Select entry ID to delete", filtered["id"].astype(int).tolist())
            if st.button("Delete selected entry", type="secondary"):
                with engine.begin() as conn:
                    conn.execute(text("DELETE FROM entries WHERE id=:id"), {"id": int(delete_id)})
                st.success("Entry deleted.")
                st.rerun()

with tab_reports:
    st.subheader("Consumption reports")
    r1, r2, r3 = st.columns(3)
    report_lf = r1.selectbox("Furnace filter", ["Both", "LF-1", "LF-2"], key="report_lf")
    date_from = r2.date_input("From date", value=date(date.today().year, 1, 1), key="date_from")
    date_to = r3.date_input("To date", value=date.today(), key="date_to")
    report = entries.copy()
    if report_lf != "Both": report = report[report["furnace"] == report_lf]
    if not report.empty: report = report[(report["entry_date"] >= date_from.isoformat()) & (report["entry_date"] <= date_to.isoformat())]
    if report.empty:
        st.info("No consumption records for the selected filters.")
    else:
        st.markdown("**Material-wise consumption**")
        pivot = report.pivot_table(index="material_name", columns="furnace", values="quantity_kg", aggfunc="sum", fill_value=0)
        for lf in ["LF-1", "LF-2"]:
            if lf not in pivot.columns: pivot[lf] = 0.0
        pivot = pivot[["LF-1", "LF-2"]]
        pivot["Total (kg)"] = pivot.sum(axis=1)
        st.dataframe(pivot.reset_index().rename(columns={"material_name":"Material"}), use_container_width=True, hide_index=True)
        st.markdown("**Heat-wise consumption**")
        heat_report = report.groupby(["furnace", "heat_id"], as_index=False).agg(Materials=("material_name", "nunique"), **{"Total consumption (kg)": ("quantity_kg", "sum")}).sort_values(["furnace", "heat_id"])
        st.dataframe(heat_report, use_container_width=True, hide_index=True)
        st.download_button("⬇️ Export report CSV", report.to_csv(index=False).encode("utf-8-sig"), file_name="LF_Consumption_Report.csv", mime="text/csv")

with tab_materials:
    st.subheader("Material master list")
    st.caption("The original 12 HMI materials are preloaded. You can add spare materials for future use.")
    mats = load_materials()
    for _, mat in mats.iterrows():
        c1, c2, c3, c4 = st.columns([0.6, 3, 1, 1])
        c1.write(int(mat["id"]))
        c2.write(str(mat["name"]))
        c3.write("Active" if mat["active"] else "Disabled")
        if c4.button("Disable" if mat["active"] else "Enable", key=f"toggle_{mat['id']}"):
            with engine.begin() as conn:
                conn.execute(text("UPDATE materials SET active=:active WHERE id=:id"), {"active": 0 if mat["active"] else 1, "id": int(mat["id"])})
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
                    conn.execute(text("INSERT INTO materials(name, active, slot_type) VALUES (:name, 1, 'Spare')"), {"name": clean_name})
                st.success(f"Added {clean_name}.")
                st.rerun()

st.divider()
st.caption("Online version: PostgreSQL database. Public-link access is enabled; anyone with the URL can use the app.")
