# app.py — Dashboard Voyages Golfiques (démo + envoi mails si SMTP configuré)
# -----------------------------------------------------------------------------
# - Mode démo par défaut : génère des commandes factices ou importe un CSV
# - KPI "Analyse de la Situation"
# - "Ensemble des Voyages" : filtres + vue Liste/Calendrier
# - Bouton "Notifier Tickets Ouverts (J<30)"
# -----------------------------------------------------------------------------

import streamlit as st
import pandas as pd
import altair as alt
from datetime import date, datetime, timedelta
import random
import smtplib
from email.mime.text import MIMEText

# ----------------------------------
# Config Streamlit
# ----------------------------------
st.set_page_config(page_title="Voyages Golfiques", page_icon="⛳", layout="wide")

# ----------------------------------
# Constantes & helpers "métier"
# ----------------------------------
TICKET_OUVERT = {"on-hold"}                # 30% payé, 70% à payer
TICKET_FERME  = {"processing", "completed"}  # solde payé

def is_open_ticket(s):   return s in TICKET_OUVERT
def is_closed_ticket(s): return s in TICKET_FERME

EXPECTED_COLUMNS = [
    "order_id",
    "customer_name",
    "email",
    "product_name",
    "departure_date",
    "status",
    "deposit_amount",
    "total_amount",
    "currency",
    "last_email_sent",
]

def seed_demo_data(n: int = 30) -> pd.DataFrame:
    first_names = ["Léa","Lucas","Chloé","Hugo","Emma","Noah","Eva","Louis","Jade","Gabriel"]
    last_names  = ["Martin","Bernard","Dubois","Thomas","Robert","Petit","Richard","Durand","Leroy","Moreau"]
    products    = ["Stage Portugal Algarve","Escapade Andalousie","Links en Écosse","Weekend Ryder Cup","Circuit Irlande"]
    currency    = "EUR"
    today_d     = date.today()
    rows = []
    for i in range(n):
        oid = 5000 + i
        fn, ln = random.choice(first_names), random.choice(last_names)
        customer = f"{fn} {ln}"
        email = f"{fn.lower()}.{ln.lower()}@exemple.com"
        prod = random.choice(products)
        # Départs entre J-15 et J+120
        delta = random.randint(-15, 120)
        dep = today_d + timedelta(days=delta)
        total = random.choice([799, 999, 1299, 1499, 1999])
        deposit = round(total * 0.30, 2)
        status = "on-hold" if delta >= 0 else "processing"
        rows.append({
            "order_id": oid,
            "customer_name": customer,
            "email": email,
            "product_name": prod,
            "departure_date": dep,
            "status": status,
            "deposit_amount": float(deposit),
            "total_amount": float(total),
            "currency": currency,
            "last_email_sent": None,
        })
    return pd.DataFrame(rows)

def ensure_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    # Normalise les colonnes et le type de date
    for col in EXPECTED_COLUMNS:
        if col not in df.columns:
            df[col] = None
    df = df[EXPECTED_COLUMNS].copy()
    df["departure_date"] = pd.to_datetime(df["departure_date"]).dt.date
    # Cast de sûreté pour les filtres/recherches
    for col in ["customer_name", "email", "product_name", "status", "currency"]:
        df[col] = df[col].astype(str)
    return df

def compute_kpis(df: pd.DataFrame):
    if df.empty:
        return dict(
            voyages_total=0, voyages_futurs=0, voyages_passes=0,
            tickets_ouverts=0, tickets_fermes=0,
            revenus=0.0, soldes=0.0, reste=0.0
        )
    tmp = df.copy()
    today = pd.Timestamp(date.today())
    tmp["is_future"] = pd.to_datetime(tmp["departure_date"]) >= today
    tmp["is_past"] = ~tmp["is_future"]

    voyages_total = len(tmp)
    voyages_futurs = int(tmp["is_future"].sum())
    voyages_passes = int(tmp["is_past"].sum())

    tickets_ouverts = int(tmp["status"].apply(is_open_ticket).sum())
    tickets_fermes = int(tmp["status"].apply(is_closed_ticket).sum())

    # Total des revenus = somme des prix totaux de tous les voyages
    revenus = float(tmp["total_amount"].fillna(0).sum())

    # Solde actuel = acompte + 70% des tickets fermés
    depots = tmp["deposit_amount"].fillna(0).sum()
    soldes_encaisses = (tmp[tmp["status"].apply(is_closed_ticket)]["total_amount"] * 0.70).fillna(0).sum()
    solde_actuel = float(depots + soldes_encaisses)

    # Solde restant = 70% des tickets ouverts
    solde_restant = float((tmp[tmp["status"].apply(is_open_ticket)]["total_amount"] * 0.70).fillna(0).sum())

    return dict(
        voyages_total=voyages_total,
        voyages_futurs=voyages_futurs,
        voyages_passes=voyages_passes,
        tickets_ouverts=tickets_ouverts,
        tickets_fermes=tickets_fermes,
        revenus=round(revenus, 2),
        soldes=round(solde_actuel, 2),
        reste=round(solde_restant, 2),
    )


def filtre_df(df: pd.DataFrame, filtres: dict) -> pd.DataFrame:
    out = df.copy()
    if filtres.get("tickets") == "Ouverts":
        out = out[out["status"].apply(is_open_ticket)]
    elif filtres.get("tickets") == "Fermés":
        out = out[out["status"].apply(is_closed_ticket)]

    today = pd.Timestamp(date.today())
    dep = pd.to_datetime(out["departure_date"])
    if filtres.get("periode") == "Futurs":
        out = out[dep >= today]
    elif filtres.get("periode") == "Passés":
        out = out[dep < today]

    q = (filtres.get("q") or "").strip().lower()
    if q:
        mask = (
            out["customer_name"].fillna("").str.lower().str.contains(q, na=False) |
            out["product_name"].fillna("").str.lower().str.contains(q, na=False) |
            out["email"].fillna("").str.lower().str.contains(q, na=False) |
            out["order_id"].astype(str).str.contains(q, na=False)
        )
        out = out[mask]
    return out

def voyages_a_notifier(df: pd.DataFrame, jours=30) -> pd.DataFrame:
    """Tickets ouverts dont le départ est dans moins de `jours` (strictement)"""
    if df.empty:
        return df
    today = pd.Timestamp(date.today())
    dep = pd.to_datetime(df["departure_date"])
    return df[
        df["status"].apply(is_open_ticket) &
        (dep >= today) &
        ((dep - today).dt.days < jours)
    ].copy()

# ----------------------------------
# Envoi d'email (réel si SMTP_* définis, sinon MOCK)
# ----------------------------------
SITE_PUBLIC_URL = st.secrets.get("SITE_PUBLIC_URL", "https://exemple.com")
SMTP_SERVER = st.secrets.get("SMTP_SERVER")
SMTP_PORT   = int(st.secrets.get("SMTP_PORT", 587))
SMTP_USER   = st.secrets.get("SMTP_USER")
SMTP_PASS   = st.secrets.get("SMTP_PASSWORD")

def send_email_real(to_email: str, subject: str, body: str) -> None:
    msg = MIMEText(body)
    msg["Subject"] = subject
    msg["From"]    = SMTP_USER
    msg["To"]      = to_email
    with smtplib.SMTP(SMTP_SERVER, SMTP_PORT) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_PASS)
        server.send_message(msg)

def send_email(to_email: str, subject: str, body: str) -> None:
    """Envoie réel si SMTP configuré, sinon logge en mode démo."""
    if SMTP_SERVER and SMTP_USER and SMTP_PASS:
        send_email_real(to_email, subject, body)
    else:
        # MOCK: affichage dans l'interface
        st.write(f"📧 [MOCK] Envoi à {to_email} — {subject}\n{body[:160]}…")

# ----------------------------------
# Sidebar : données d'entrée (démo/CSV)
# ----------------------------------
with st.sidebar:
    st.header("🧪 Données")
    col_a, col_b = st.columns(2)
    with col_a:
        if st.button("✨ Générer démo (30)", use_container_width=True):
            st.session_state.df_orders = seed_demo_data(30)
            st.success("Données de démonstration générées ✅")
    with col_b:
        if st.button("🧹 Réinitialiser", use_container_width=True):
            st.session_state.df_orders = pd.DataFrame(columns=EXPECTED_COLUMNS)
            st.success("Nettoyé ✅")

    uploaded = st.file_uploader(
        "Importer CSV (colonnes standard)", type=["csv"], help=", ".join(EXPECTED_COLUMNS)
    )
    if uploaded is not None:
        try:
            df_imp = pd.read_csv(uploaded)
            st.session_state.df_orders = ensure_dataframe(df_imp)
            st.success(f"Import CSV terminé: {len(st.session_state.df_orders)} lignes ✅")
        except Exception as e:
            st.error(f"Échec import CSV: {e}")

    st.divider()
    SITE_PUBLIC_URL = st.text_input("URL publique (lien de paiement)", value=SITE_PUBLIC_URL)

# Init mémoire (jeu mini auto si vide)
if "df_orders" not in st.session_state or st.session_state.df_orders is None or st.session_state.df_orders.empty:
    st.session_state.df_orders = ensure_dataframe(seed_demo_data(12))
    st.info("Mode démo actif : un petit jeu de données a été chargé automatiquement.")

# DataFrame de travail
df_orders = ensure_dataframe(st.session_state.df_orders.copy())

# ----------------------------------
# Bloc 1 — Analyse de la Situation (structure hiérarchique)
# ----------------------------------
st.header("📊 Analyse de la Situation")

# Calcul des KPI
kpis = compute_kpis(df_orders)
currency = df_orders["currency"].mode().iat[0] if not df_orders.empty else "EUR"

# Colonnes : Voyage à gauche, Revenus à droite
col_voyage, col_revenus = st.columns(2)

with col_voyage:
    st.subheader("Voyage")
    # Metric principale
    st.metric("Total", kpis["voyages_total"])
    # Sous-metrics alignées
    sub_col1, sub_col2 = st.columns(2)
    with sub_col1:
        st.metric("Tickets Ouverts", kpis["tickets_ouverts"])
    with sub_col2:
        st.metric("Tickets Fermés", kpis["tickets_fermes"])

with col_revenus:
    st.subheader("Revenus")
    # Metric principale
    st.metric("Total", f"{kpis['revenus']:,.2f} {currency}")
    # Sous-metrics alignées
    sub_col1, sub_col2 = st.columns(2)
    with sub_col1:
        st.metric("Solde actuel", f"{kpis['soldes']:,.2f} {currency}")
    with sub_col2:
        st.metric("Solde restant", f"{kpis['reste']:,.2f} {currency}")

st.divider()

# --------------------------
# Bloc — Ensemble des Voyages
# --------------------------
st.header("🧾 Ensemble des Voyages")

# --- Paramètres email dans la sidebar
with st.sidebar.expander("📧 Paramètres email notification"):
    subject_email = st.text_input(
        "Objet de l'email",
        value="Solde (70%) à régler – Voyage golfique"
    )
    body_template = st.text_area(
        "Corps de l'email",
        value="""Bonjour {nom},

Votre voyage “{voyage}” approche.
Merci de régler le solde (70%) via ce lien sécurisé :
{lien_paiement}

Date de départ : {date_depart}
Référence commande : #{commande}

Sportivement,
L’équipe Voyages Golfiques
"""
    )
    st.caption("Variables disponibles : {nom}, {voyage}, {lien_paiement}, {date_depart}, {commande}")

# --- Filtres
colf1, colf2, colf3 = st.columns([1,1,3])
with colf1:
    periode = st.selectbox("Période", ["Global", "Futurs", "Passés"])
with colf2:
    tickets = st.selectbox("Tickets", ["Tous", "Ouverts", "Fermés"])
with colf3:
    q = st.text_input("Recherche (nom, email, ID, voyage)", value="")

df_view = filtre_df(df_orders, {"periode": periode, "tickets": tickets, "q": q})

# --- Bouton notifier (tickets ouverts <31j)
to_notify = voyages_a_notifier(df_view, jours=31)

if st.button(f"✉️ Notifier Tickets Ouverts (<31j) — {len(to_notify)}", use_container_width=True):
    if to_notify.empty:
        st.info("Aucun ticket à notifier.")
    else:
        envoyes = 0
        for _, r in to_notify.iterrows():
            payment_link = f"{SITE_PUBLIC_URL}/checkout/order-pay/{int(r['order_id'])}/?pay_for_order=true"
            body_filled = body_template.format(
                nom=r["customer_name"],
                voyage=r["product_name"],
                lien_paiement=payment_link,
                date_depart=pd.to_datetime(r["departure_date"]).strftime("%d/%m/%Y"),
                commande=int(r["order_id"])
            )
            try:
                if SMTP_SERVER and SMTP_USER and SMTP_PASSWORD:
                    send_email(r["email"], subject_email, body_filled)  # fonction SMTP réelle
                else:
                    st.write(f"📧 Email prêt pour {r['email']} (cmd #{int(r['order_id'])})")
                    st.code(body_filled)
                envoyes += 1
            except Exception as e:
                st.error(f"Échec envoi à {r['email']} : {e}")
        if envoyes:
            st.success(f"{envoyes} notification(s) envoyée(s) ou préparée(s).")

# --- Sélecteur de vue
vue = st.radio(
    "Affichage",
    ["Liste", "État des paiements", "Taux de Recouvrement"],
    index=0,
    horizontal=True
)

# --- Vue 1 : Liste
if vue == "Liste":
    if not df_view.empty:
        df_tbl = df_view.copy().sort_values("departure_date")
        df_tbl["departure_date"] = pd.to_datetime(df_tbl["departure_date"]).dt.strftime("%Y-%m-%d")
        df_tbl = df_tbl[[
            "order_id","customer_name","email","product_name","departure_date","status","deposit_amount","total_amount","currency"
        ]].rename(columns={
            "order_id": "ID",
            "customer_name": "Nom & Prénom",
            "product_name": "Voyage",
            "departure_date": "Départ",
            "status": "Statut",
            "deposit_amount": "Acompte (30%)",
            "total_amount": "Total",
            "currency": "Devise"
        })
        st.dataframe(df_tbl, use_container_width=True, height=420)
    else:
        st.info("Aucun voyage pour ce filtre.")

elif vue == "État des paiements":
    if df_view.empty:
        st.info("Aucun voyage pour ce filtre.")
    else:
        st.markdown(
            """
            **Légende :**
            - 🟧 **Orange** : Ticket ouvert et départ dans <30 jours  
            - 🟩 **Vert** : Ticket fermé (solde payé)  
            - ⬜ **Blanc** : Ticket ouvert et départ dans ≥30 jours
            """
        )
        today = pd.Timestamp.today()
        df_matrix = df_view.copy()
        df_matrix["days_to_departure"] = (pd.to_datetime(df_matrix["departure_date"]) - today).dt.days
        df_matrix["etat_ticket"] = df_matrix.apply(
            lambda r: (
                "ferme" if is_closed_ticket(r["status"])
                else "ouvert_<30j" if r["days_to_departure"] < 30
                else "ouvert_>30j"
            ),
            axis=1
        )

        # PRIORITÉ d'état pour résoudre les doublons (client, voyage)
        prio = {"ouvert_>30j": 0, "ferme": 1, "ouvert_<30j": 2}
        df_matrix["prio"] = df_matrix["etat_ticket"].map(prio).fillna(0).astype(int)

        # Utiliser un identifiant client plus fiable que juste le nom (ex: "Nom <email>")
        df_matrix["client_id"] = df_matrix["customer_name"].fillna("") + " <" + df_matrix["email"].fillna("") + ">"

        # Garder, pour chaque (client, voyage), l'état à plus haute priorité
        best = (
            df_matrix.sort_values("prio", ascending=False)
                     .drop_duplicates(subset=["client_id", "product_name"])
        )

        # Pivot sans doublons désormais
        pivot = best.pivot(index="client_id", columns="product_name", values="etat_ticket")

        def color_tickets(val):
            if val == "ouvert_<30j":
                return "background-color: orange; color: black"
            elif val == "ferme":
                return "background-color: lightgreen; color: black"
            elif val == "ouvert_>30j":
                return "background-color: white; color: black"
            return ""

        st.dataframe(pivot.style.applymap(color_tickets))

# --- Vue 3 : Taux de Recouvrement
elif vue == "Taux de Recouvrement":
    if df_view.empty:
        st.info("Aucun voyage pour ce filtre.")
    else:
        st.markdown(
            """
            **Légende :**
            - 🟧 **Orange** : moins de 50% des tickets fermés  
            - ⬜ **Blanc** : entre 50% et 99% fermés  
            - 🟩 **Vert** : 100% fermés
            """
        )
        df_fill = df_view.copy()
        grouped = df_fill.groupby(["departure_date", "product_name"]).apply(
            lambda g: 100 * g["status"].apply(is_closed_ticket).sum() / len(g)
        ).reset_index(name="taux")

        pivot_fill = grouped.pivot(index="departure_date", columns="product_name", values="taux")

        def color_fill(val):
            if pd.isna(val):
                return ""
            if val < 50:
                return "background-color: orange; color: black"
            elif val < 100:
                return "background-color: white; color: black"
            else:
                return "background-color: lightgreen; color: black"

        st.dataframe(pivot_fill.style.applymap(color_fill).format("{:.0f}%"))

