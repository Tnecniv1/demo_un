import streamlit as st
import pandas as pd
import altair as alt
from datetime import date, timedelta
from woocommerce import API

# --- Connexion WooCommerce
def fetch_orders_from_wc():
    wcapi = API(
        url=st.secrets["WC_URL"],
        consumer_key=st.secrets["WC_KEY"],
        consumer_secret=st.secrets["WC_SECRET"],
        version="wc/v3",
        timeout=30
    )
    orders = []
    page = 1
    while True:
        r = wcapi.get("orders", params={"per_page": 100, "page": page})
        if r.status_code != 200:
            st.error(f"Erreur API WooCommerce : {r.status_code} – {r.text}")
            break
        data = r.json()
        if not data:
            break
        orders.extend(data)
        page += 1

    rows = []
    for o in orders:
        item = o["line_items"][0] if o["line_items"] else None
        product_name = item["name"] if item else ""
        departure_date = None
        deposit_amount = 0.0
        total_amount = float(o["total"])

        if item and "meta_data" in item:
            for m in item["meta_data"]:
                if "departure" in m["key"].lower():
                    departure_date = m["value"]
                if "deposit" in m["key"].lower():
                    deposit_amount = float(m["value"])

        rows.append({
            "order_id": o["id"],
            "customer_name": f"{o['billing']['first_name']} {o['billing']['last_name']}",
            "email": o["billing"]["email"],
            "product_name": product_name,
            "departure_date": departure_date,
            "status": o["status"],
            "deposit_amount": deposit_amount,
            "total_amount": total_amount,
            "currency": o["currency"],
            "last_email_sent": None
        })

    return pd.DataFrame(rows)

# --- Fonctions métier
TICKET_OUVERT = {"on-hold"}
TICKET_FERME = {"processing", "completed"}

def is_open_ticket(s): return s in TICKET_OUVERT
def is_closed_ticket(s): return s in TICKET_FERME

def compute_kpis(df: pd.DataFrame):
    today = pd.Timestamp(date.today())
    df["is_future"] = pd.to_datetime(df["departure_date"]) >= today
    voyages_total = len(df)
    tickets_ouverts = int(df["status"].apply(is_open_ticket).sum())
    tickets_fermes = int(df["status"].apply(is_closed_ticket).sum())
    depots = df["deposit_amount"].fillna(0).sum()
    soldes_encaisses = (df[df["status"].apply(is_closed_ticket)]["total_amount"] * 0.70).fillna(0).sum()
    revenus = float(depots + (df["total_amount"] * 0.70).fillna(0).sum() - ((df["status"].apply(is_open_ticket)) * (df["total_amount"] * 0.70)).fillna(0).sum())
    soldes = float(soldes_encaisses)
    reste = float((df[df["status"].apply(is_open_ticket)]["total_amount"] * 0.70).fillna(0).sum())
    return dict(
        voyages_total=voyages_total,
        tickets_ouverts=tickets_ouverts,
        tickets_fermes=tickets_fermes,
        revenus=round(soldes + reste, 2),
        soldes=round(soldes, 2),
        reste=round(reste, 2),
    )

def filtre_df(df: pd.DataFrame, filtres: dict) -> pd.DataFrame:
    out = df.copy()
    if filtres.get("tickets") == "Ouverts":
        out = out[out["status"].apply(is_open_ticket)]
    elif filtres.get("tickets") == "Fermés":
        out = out[out["status"].apply(is_closed_ticket)]
    if filtres.get("periode") == "Futurs":
        out = out[pd.to_datetime(out["departure_date"]) >= pd.Timestamp(date.today())]
    elif filtres.get("periode") == "Passés":
        out = out[pd.to_datetime(out["departure_date"]) < pd.Timestamp(date.today())]
    q = (filtres.get("q") or "").strip().lower()
    if q:
        mask = (
            out["customer_name"].str.lower().str.contains(q, na=False) |
            out["product_name"].str.lower().str.contains(q, na=False) |
            out["email"].str.lower().str.contains(q, na=False) |
            out["order_id"].astype(str).str.contains(q, na=False)
        )
        out = out[mask]
    return out

def voyages_a_notifier(df: pd.DataFrame, jours=30) -> pd.DataFrame:
    today = pd.Timestamp(date.today())
    dep = pd.to_datetime(df["departure_date"])
    return df[
        df["status"].apply(is_open_ticket) &
        (dep >= today) &
        ((dep - today).dt.days < jours)
    ]

# --- App
st.set_page_config(page_title="Voyages Golfiques", page_icon="⛳", layout="wide")
st.title("⛳ Tableau de bord Voyages & Paiements")

try:
    df_orders = fetch_orders_from_wc()
    df_orders["departure_date"] = pd.to_datetime(df_orders["departure_date"]).dt.date
except Exception as e:
    st.error(f"Erreur lors du chargement des données : {e}")
    st.stop()

# --- Analyse de la Situation
kpis = compute_kpis(df_orders)
col1, col2 = st.columns(2)
with col1:
    st.subheader("Voyages")
    st.metric("Total", kpis["voyages_total"])
    st.metric("Tickets Ouverts", kpis["tickets_ouverts"])
    st.metric("Tickets Fermés", kpis["tickets_fermes"])
with col2:
    st.subheader("Revenus")
    st.metric("Total", f"{kpis['revenus']:,.2f} €")
    st.metric("Solde actuel", f"{kpis['soldes']:,.2f} €")
    st.metric("Solde restant", f"{kpis['reste']:,.2f} €")

st.divider()

# --- Ensemble des Voyages
st.subheader("Ensemble des Voyages")
colf1, colf2, colf3, colf4 = st.columns([1,1,2,2])
with colf1:
    periode = st.selectbox("Période", ["Global", "Futurs", "Passés"])
with colf2:
    tickets = st.selectbox("Tickets", ["Tous", "Ouverts", "Fermés"])
with colf3:
    q = st.text_input("Recherche", value="")
with colf4:
    vue = st.selectbox("Vue", ["Liste", "État des paiements", "Taux de recouvrement"])

df_view = filtre_df(df_orders, {"periode": periode, "tickets": tickets, "q": q})
to_notify = voyages_a_notifier(df_view, jours=30)

if st.button(f"✉️ Notifier Tickets Ouverts (J<30) — {len(to_notify)}"):
    for _, r in to_notify.iterrows():
        st.write(f"Notification envoyée à {r['email']} pour commande #{r['order_id']}")

if vue == "Liste":
    st.dataframe(df_view, use_container_width=True)
elif vue == "État des paiements":
    if not df_view.empty:
        today = pd.Timestamp.today()
        df_matrix = df_view.copy()
        df_matrix["days_to_departure"] = (pd.to_datetime(df_matrix["departure_date"]) - today).dt.days
        df_matrix["etat_ticket"] = df_matrix.apply(
            lambda r: (
                "ouvert_<30j" if is_open_ticket(r["status"]) and r["days_to_departure"] < 30
                else "ferme" if is_closed_ticket(r["status"])
                else "ouvert_>30j"
            ), axis=1
        )
        prio = {"ouvert_>30j": 0, "ferme": 1, "ouvert_<30j": 2}
        df_matrix["prio"] = df_matrix["etat_ticket"].map(prio).fillna(0).astype(int)
        df_matrix["client_id"] = df_matrix["customer_name"].fillna("") + " <" + df_matrix["email"].fillna("") + ">"
        best = df_matrix.sort_values("prio", ascending=False).drop_duplicates(subset=["client_id", "product_name"])
        pivot = best.pivot(index="client_id", columns="product_name", values="etat_ticket")
        def color_tickets(val):
            if val == "ouvert_<30j": return "background-color: orange"
            if val == "ferme": return "background-color: lightgreen"
            if val == "ouvert_>30j": return "background-color: white"
            return ""
        st.dataframe(pivot.style.applymap(color_tickets))
elif vue == "Taux de recouvrement":
    if not df_view.empty:
        grouped = df_view.groupby("product_name").apply(
            lambda g: round(100 * g[g["status"].apply(is_closed_ticket)].shape[0] / g.shape[0], 0)
        ).reset_index(name="taux")
        chart = alt.Chart(grouped).mark_bar().encode(
            x=alt.X("product_name:N", title="Voyage"),
            y=alt.Y("taux:Q", title="% Paiement"),
            color=alt.condition(
                alt.datum.taux < 50, alt.value("orange"),
                alt.condition(alt.datum.taux < 100, alt.value("white"), alt.value("green"))
            ),
            tooltip=["product_name", "taux"]
        )
        st.altair_chart(chart, use_container_width=True)
