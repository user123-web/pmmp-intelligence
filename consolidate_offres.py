import json
import os
import re
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


# ============================================================
# CONFIGURATION
# ============================================================

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "host=127.0.0.1 port=5432 dbname=pmmp_offres user=postgres password=postgres",
)

DROP_CONSOLIDATED_TABLE = False


# ============================================================
# OUTILS GÉNÉRAUX
# ============================================================

def clean_text(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def is_empty(value):
    if value is None:
        return True

    if isinstance(value, str) and not value.strip():
        return True

    if isinstance(value, list) and len(value) == 0:
        return True

    return False


def first_non_empty(values):
    for value in values:
        if not is_empty(value):
            return value
    return None


def longest_text(values):
    cleaned = [clean_text(v) for v in values if not is_empty(v)]

    if not cleaned:
        return None

    return max(cleaned, key=len)


def most_common_text(values):
    cleaned = [clean_text(v) for v in values if not is_empty(v)]

    if not cleaned:
        return None

    counter = Counter(cleaned)
    return counter.most_common(1)[0][0]


def json_safe(value):
    if isinstance(value, Decimal):
        return float(value)

    if isinstance(value, datetime):
        return value.isoformat(sep=" ")

    if isinstance(value, dict):
        return {key: json_safe(val) for key, val in value.items()}

    if isinstance(value, list):
        return [json_safe(item) for item in value]

    return value


def as_list(value):
    if value is None:
        return []

    if isinstance(value, list):
        return value

    if isinstance(value, str):
        value = value.strip()

        if not value:
            return []

        try:
            parsed = json.loads(value)
            if isinstance(parsed, list):
                return parsed
        except Exception:
            pass

        return [value]

    return [value]


def unique_list(values):
    result = []
    seen = set()

    for value in values:
        for item in as_list(value):
            if isinstance(item, dict):
                key = json.dumps(item, ensure_ascii=False, sort_keys=True)
            else:
                key = clean_text(item).lower()

            if not key:
                continue

            if key not in seen:
                seen.add(key)
                result.append(item)

    return result


def to_number_or_none(value):
    if value is None:
        return None

    if isinstance(value, Decimal):
        return float(value)

    if isinstance(value, (int, float)):
        return value

    value = str(value).strip()

    if not value:
        return None

    match = re.search(r"\d[\d\s.,]*", value)

    if not match:
        return None

    number = match.group(0)
    number = number.replace("\u00a0", " ")
    number = number.replace(" ", "")

    if "." in number and "," in number:
        if number.rfind(",") > number.rfind("."):
            number = number.replace(".", "")
            number = number.replace(",", ".")
        else:
            number = number.replace(",", "")

    elif "," in number:
        number = number.replace(",", ".")

    elif "." in number:
        parts = number.split(".")
        if len(parts[-1]) == 3:
            number = number.replace(".", "")

    try:
        result = float(number)

        if result.is_integer():
            return int(result)

        return result

    except Exception:
        return None


def mask_database_url(database_url):
    return re.sub(r"password=([^ ]+)", "password=***", database_url)


# ============================================================
# OUTILS DATE
# ============================================================

def parse_datetime_value(value):
    if value is None:
        return None

    if isinstance(value, datetime):
        return value

    value = clean_text(value)

    if not value:
        return None

    possible_formats = [
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%d/%m/%Y %H:%M",
        "%d-%m-%Y %H:%M",
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%d/%m/%Y",
        "%d-%m-%Y",
    ]

    for fmt in possible_formats:
        try:
            return datetime.strptime(value, fmt)
        except Exception:
            pass

    return None


def is_valid_date_parts(day, month, year):
    try:
        day = int(day)
        month = int(month)
        year = int(year)

        if year < 100:
            year += 2000

        if year < 2024 or year > 2100:
            return False

        datetime(year, month, day)
        return True

    except Exception:
        return False


def extract_datetimes_from_text(text):
    if not text:
        return []

    text = clean_text(text)
    results = []

    pattern_fr = r"(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})(?:\s*(?:a|à|avant|vers)?\s*(\d{1,2})[:hH](\d{2}))?"

    for match in re.finditer(pattern_fr, text):
        day = int(match.group(1))
        month = int(match.group(2))
        year = int(match.group(3))

        if year < 100:
            year += 2000

        hour = int(match.group(4)) if match.group(4) else 23
        minute = int(match.group(5)) if match.group(5) else 59

        if is_valid_date_parts(day, month, year):
            results.append(
                {
                    "text": match.group(0),
                    "datetime": datetime(year, month, day, hour, minute),
                }
            )

    pattern_iso = r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})(?:\s*(?:a|à|avant|vers)?\s*(\d{1,2})[:hH](\d{2}))?"

    for match in re.finditer(pattern_iso, text):
        year = int(match.group(1))
        month = int(match.group(2))
        day = int(match.group(3))

        hour = int(match.group(4)) if match.group(4) else 23
        minute = int(match.group(5)) if match.group(5) else 59

        if is_valid_date_parts(day, month, year):
            results.append(
                {
                    "text": match.group(0),
                    "datetime": datetime(year, month, day, hour, minute),
                }
            )

    return results


def choose_best_date(docs):
    candidates = []

    for doc in docs:
        date_ts = parse_datetime_value(doc.get("date_limite_remise_plis_ts"))
        date_text = doc.get("date_limite_remise_plis_text")

        if date_ts:
            candidates.append(
                {
                    "text": date_text,
                    "datetime": date_ts,
                    "file_name": doc.get("file_name"),
                }
            )

        for extracted in extract_datetimes_from_text(date_text):
            candidates.append(
                {
                    "text": extracted["text"],
                    "datetime": extracted["datetime"],
                    "file_name": doc.get("file_name"),
                }
            )

    if not candidates:
        return None, None

    best = max(candidates, key=lambda x: x["datetime"])

    return best["text"], best["datetime"]


# ============================================================
# REGROUPEMENT PAR OFFRE
# ============================================================

def extract_offer_folder(file_path):
    if not file_path:
        return None

    parts = re.split(r"[\\/]+", str(file_path))

    for index, part in enumerate(parts):
        if part == "files" and index + 1 < len(parts):
            return parts[index + 1]

    try:
        return Path(file_path).parent.name
    except Exception:
        return None


def make_offer_key(doc):
    ref = clean_text(doc.get("source_ref_consultation"))
    org = clean_text(doc.get("source_org_acronyme"))

    if ref and org:
        return f"{ref}__{org}"

    if ref:
        return ref

    folder = extract_offer_folder(doc.get("file_path"))

    if folder:
        return f"folder__{folder}"

    return f"unknown__{doc.get('id')}"


def group_documents_by_offer(docs):
    grouped = defaultdict(list)

    for doc in docs:
        key = make_offer_key(doc)
        grouped[key].append(doc)

    return grouped


# ============================================================
# CHOIX DES MONTANTS
# ============================================================

def collect_amount_candidates(docs, amount_field, text_field):
    candidates = []

    for doc in docs:
        amount = to_number_or_none(doc.get(amount_field))
        text = doc.get(text_field)

        if amount is None:
            continue

        if amount <= 0:
            continue

        candidates.append(
            {
                "amount": amount,
                "text": text,
                "file_name": doc.get("file_name"),
            }
        )

    return candidates


def choose_amount_candidate(candidates, strategy="mode"):
    if not candidates:
        return None, None

    if strategy == "min":
        best = min(candidates, key=lambda x: x["amount"])
        return best["text"], best["amount"]

    if strategy == "max":
        best = max(candidates, key=lambda x: x["amount"])
        return best["text"], best["amount"]

    counter = Counter(candidate["amount"] for candidate in candidates)
    max_count = max(counter.values())
    best_amounts = [amount for amount, count in counter.items() if count == max_count]
    best_amount = min(best_amounts)

    for candidate in candidates:
        if candidate["amount"] == best_amount:
            return candidate["text"], candidate["amount"]

    return None, None


def choose_caution_and_estimation(docs):
    caution_candidates = collect_amount_candidates(
        docs,
        "caution_provisoire_montant",
        "caution_provisoire_text",
    )

    estimation_candidates = collect_amount_candidates(
        docs,
        "estimation_montant",
        "estimation_text",
    )

    caution_text = None
    caution_amount = None
    estimation_text = None
    estimation_amount = None

    if caution_candidates and estimation_candidates:
        caution_text, caution_amount = choose_amount_candidate(caution_candidates, strategy="min")
        estimation_text, estimation_amount = choose_amount_candidate(estimation_candidates, strategy="max")

        if (
            caution_amount is not None
            and estimation_amount is not None
            and caution_amount > estimation_amount
        ):
            caution_text, estimation_text = estimation_text, caution_text
            caution_amount, estimation_amount = estimation_amount, caution_amount

    elif caution_candidates:
        caution_text, caution_amount = choose_amount_candidate(caution_candidates, strategy="mode")

    elif estimation_candidates:
        estimation_text, estimation_amount = choose_amount_candidate(estimation_candidates, strategy="mode")

    caution_devise = "MAD" if caution_amount is not None else None
    estimation_devise = "MAD" if estimation_amount is not None else None

    return {
        "caution_provisoire_text": caution_text,
        "caution_provisoire_montant": caution_amount,
        "caution_provisoire_devise": caution_devise,
        "estimation_text": estimation_text,
        "estimation_montant": estimation_amount,
        "estimation_devise": estimation_devise,
        "caution_candidates": caution_candidates,
        "estimation_candidates": estimation_candidates,
    }


# ============================================================
# QUALITÉ CONSOLIDATION
# ============================================================

def compute_score(offer):
    score = 0

    important_fields = [
        "objet",
        "acheteur_public",
        "date_limite_remise_plis_text",
        "caution_provisoire_montant",
        "estimation_montant",
        "categorie",
        "procedure_marche",
        "detail_url",
    ]

    for field in important_fields:
        if not is_empty(offer.get(field)):
            score += 1

    return score


def compute_confidence(score):
    if score >= 5:
        return "eleve"

    if score >= 3:
        return "moyen"

    return "faible"


# ============================================================
# CONSOLIDATION D'UNE OFFRE
# ============================================================

def consolidate_one_offer(offer_key, docs):
    source_ref = first_non_empty(doc.get("source_ref_consultation") for doc in docs)
    source_org = first_non_empty(doc.get("source_org_acronyme") for doc in docs)

    # IMPORTANT :
    # Ces deux champs viennent du scraper.
    # Ils permettent d'ouvrir la vraie offre PMMP dans l'interface.
    detail_url = first_non_empty(doc.get("detail_url") for doc in docs)
    dce_url = first_non_empty(doc.get("dce_url") for doc in docs)

    reference = most_common_text(
        [doc.get("reference") for doc in docs]
        + [doc.get("source_ref_consultation") for doc in docs]
    )

    objet = longest_text(doc.get("objet") for doc in docs)
    acheteur = most_common_text(doc.get("acheteur_public") for doc in docs)

    date_text, date_ts = choose_best_date(docs)

    amounts = choose_caution_and_estimation(docs)

    lots = unique_list(doc.get("lots") for doc in docs)
    pieces = unique_list(doc.get("pieces_demandees") for doc in docs)
    criteres = unique_list(doc.get("criteres_attribution") for doc in docs)
    exigences = unique_list(doc.get("exigences_techniques") for doc in docs)
    mots_cles = unique_list(doc.get("mots_cles") for doc in docs)
    preuves = unique_list(doc.get("preuves") for doc in docs)

    resume = longest_text(doc.get("resume") for doc in docs)

    offer = {
        "offer_key": offer_key,

        "source_ref_consultation": source_ref,
        "source_org_acronyme": source_org,

        "detail_url": detail_url,
        "dce_url": dce_url,

        "reference": reference,
        "objet": objet,
        "acheteur_public": acheteur,

        "date_limite_remise_plis_text": date_text,
        "date_limite_remise_plis_ts": date_ts,

        "caution_provisoire_text": amounts["caution_provisoire_text"],
        "caution_provisoire_montant": amounts["caution_provisoire_montant"],
        "caution_provisoire_devise": amounts["caution_provisoire_devise"],

        "estimation_text": amounts["estimation_text"],
        "estimation_montant": amounts["estimation_montant"],
        "estimation_devise": amounts["estimation_devise"],

        "budget_text": first_non_empty(doc.get("budget_text") for doc in docs),
        "budget_montant": first_non_empty(doc.get("budget_montant") for doc in docs),
        "budget_devise": first_non_empty(doc.get("budget_devise") for doc in docs),

        "lieu_execution": longest_text(doc.get("lieu_execution") for doc in docs),
        "procedure_marche": most_common_text(doc.get("procedure_marche") for doc in docs),
        "categorie": most_common_text(doc.get("categorie") for doc in docs),
        "delai_execution": longest_text(doc.get("delai_execution") for doc in docs),
        "validite_offres": longest_text(doc.get("validite_offres") for doc in docs),
        "visite_lieux": longest_text(doc.get("visite_lieux") for doc in docs),

        "lots": lots,
        "pieces_demandees": pieces,
        "criteres_attribution": criteres,
        "exigences_techniques": exigences,
        "mots_cles": mots_cles,
        "preuves": preuves,

        "resume": resume,

        "document_ids": [doc.get("id") for doc in docs],
        "file_names": [doc.get("file_name") for doc in docs],
        "file_paths": [doc.get("file_path") for doc in docs],
        "document_count": len(docs),

        "json_raw": {
            "offer_key": offer_key,
            "detail_url": detail_url,
            "dce_url": dce_url,
            "documents": [
                {
                    "id": doc.get("id"),
                    "file_name": doc.get("file_name"),
                    "objet": doc.get("objet"),
                    "date_limite": doc.get("date_limite_remise_plis_text"),
                    "caution": json_safe(doc.get("caution_provisoire_montant")),
                    "estimation": json_safe(doc.get("estimation_montant")),
                    "detail_url": doc.get("detail_url"),
                    "dce_url": doc.get("dce_url"),
                }
                for doc in docs
            ],
            "caution_candidates": json_safe(amounts["caution_candidates"]),
            "estimation_candidates": json_safe(amounts["estimation_candidates"]),
        },
    }

    score = compute_score(offer)

    offer["score_donnees"] = score
    offer["niveau_confiance"] = compute_confidence(score)

    return offer


# ============================================================
# POSTGRESQL
# ============================================================

def get_connection():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def init_database():
    with get_connection() as conn:
        with conn.cursor() as cur:
            if DROP_CONSOLIDATED_TABLE:
                cur.execute("DROP TABLE IF EXISTS offres_consolidees")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS offres_consolidees (
                    id SERIAL PRIMARY KEY,

                    offer_key TEXT NOT NULL UNIQUE,

                    source_ref_consultation TEXT,
                    source_org_acronyme TEXT,

                    detail_url TEXT,
                    dce_url TEXT,

                    reference TEXT,
                    objet TEXT,
                    acheteur_public TEXT,

                    date_limite_remise_plis_text TEXT,
                    date_limite_remise_plis_ts TIMESTAMP,

                    caution_provisoire_text TEXT,
                    caution_provisoire_montant NUMERIC,
                    caution_provisoire_devise TEXT,

                    estimation_text TEXT,
                    estimation_montant NUMERIC,
                    estimation_devise TEXT,

                    budget_text TEXT,
                    budget_montant NUMERIC,
                    budget_devise TEXT,

                    lieu_execution TEXT,
                    procedure_marche TEXT,
                    categorie TEXT,
                    delai_execution TEXT,
                    validite_offres TEXT,
                    visite_lieux TEXT,

                    lots JSONB DEFAULT '[]'::jsonb,
                    pieces_demandees JSONB DEFAULT '[]'::jsonb,
                    criteres_attribution JSONB DEFAULT '[]'::jsonb,
                    exigences_techniques JSONB DEFAULT '[]'::jsonb,
                    mots_cles JSONB DEFAULT '[]'::jsonb,
                    preuves JSONB DEFAULT '[]'::jsonb,

                    resume TEXT,
                    niveau_confiance TEXT,
                    score_donnees INTEGER,

                    document_ids JSONB DEFAULT '[]'::jsonb,
                    file_names JSONB DEFAULT '[]'::jsonb,
                    file_paths JSONB DEFAULT '[]'::jsonb,
                    document_count INTEGER,

                    consolidated_at TIMESTAMP NOT NULL DEFAULT NOW(),

                    json_raw JSONB NOT NULL
                )
                """
            )

            # Si la table existait déjà avant, ces lignes ajoutent les colonnes manquantes.
            cur.execute(
                """
                ALTER TABLE offres_consolidees
                ADD COLUMN IF NOT EXISTS detail_url TEXT
                """
            )

            cur.execute(
                """
                ALTER TABLE offres_consolidees
                ADD COLUMN IF NOT EXISTS dce_url TEXT
                """
            )

            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_offres_consolidees_ref
                ON offres_consolidees (source_ref_consultation)
                """
            )

            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_offres_consolidees_date
                ON offres_consolidees (date_limite_remise_plis_ts)
                """
            )

            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_offres_consolidees_caution
                ON offres_consolidees (caution_provisoire_montant)
                """
            )

            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_offres_consolidees_estimation
                ON offres_consolidees (estimation_montant)
                """
            )

            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_offres_consolidees_json
                ON offres_consolidees USING GIN (json_raw)
                """
            )

        conn.commit()


def load_documents():
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT *
                FROM documents_analyses
                ORDER BY source_ref_consultation, source_org_acronyme, id
                """
            )

            return cur.fetchall()


def save_consolidated_offer(offer):
    columns = [
        "offer_key",

        "source_ref_consultation",
        "source_org_acronyme",

        "detail_url",
        "dce_url",

        "reference",
        "objet",
        "acheteur_public",

        "date_limite_remise_plis_text",
        "date_limite_remise_plis_ts",

        "caution_provisoire_text",
        "caution_provisoire_montant",
        "caution_provisoire_devise",

        "estimation_text",
        "estimation_montant",
        "estimation_devise",

        "budget_text",
        "budget_montant",
        "budget_devise",

        "lieu_execution",
        "procedure_marche",
        "categorie",
        "delai_execution",
        "validite_offres",
        "visite_lieux",

        "lots",
        "pieces_demandees",
        "criteres_attribution",
        "exigences_techniques",
        "mots_cles",
        "preuves",

        "resume",
        "niveau_confiance",
        "score_donnees",

        "document_ids",
        "file_names",
        "file_paths",
        "document_count",

        "consolidated_at",

        "json_raw",
    ]

    values = []

    for column in columns:
        if column == "consolidated_at":
            values.append(datetime.now())
            continue

        value = offer.get(column)

        if column in [
            "lots",
            "pieces_demandees",
            "criteres_attribution",
            "exigences_techniques",
            "mots_cles",
            "preuves",
            "document_ids",
            "file_names",
            "file_paths",
            "json_raw",
        ]:
            values.append(Jsonb(json_safe(value)))
        else:
            values.append(value)

    placeholders = ", ".join(["%s"] * len(columns))
    columns_sql = ", ".join(columns)

    update_columns = [column for column in columns if column != "offer_key"]
    update_sql = ", ".join([f"{column} = EXCLUDED.{column}" for column in update_columns])

    sql = f"""
        INSERT INTO offres_consolidees ({columns_sql})
        VALUES ({placeholders})
        ON CONFLICT (offer_key)
        DO UPDATE SET
            {update_sql}
    """

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, values)

        conn.commit()


# ============================================================
# MAIN
# ============================================================

def main():
    print("Consolidation des offres lancée")
    print("Base PostgreSQL :", mask_database_url(DATABASE_URL))

    init_database()

    docs = load_documents()

    print("Documents analysés chargés :", len(docs))

    if not docs:
        print("Aucun document trouvé dans documents_analyses.")
        print("Lance d'abord : python -u process_dce_ai_postgres.py")
        return

    grouped = group_documents_by_offer(docs)

    print("Nombre d'offres détectées :", len(grouped))

    for offer_key, offer_docs in grouped.items():
        offer = consolidate_one_offer(offer_key, offer_docs)
        save_consolidated_offer(offer)

        print()
        print("Offre consolidée :", offer_key)
        print("Documents :", offer["document_count"])
        print("Objet :", offer.get("objet"))
        print("Date limite :", offer.get("date_limite_remise_plis_text"))
        print("Caution :", offer.get("caution_provisoire_montant"))
        print("Estimation :", offer.get("estimation_montant"))
        print("Lien PMMP :", offer.get("detail_url"))
        print("Lien DCE :", offer.get("dce_url"))
        print("Confiance :", offer.get("niveau_confiance"))

    print()
    print("====================================")
    print("Consolidation terminée.")
    print("Table finale : offres_consolidees")
    print("Les liens PMMP detail_url et dce_url sont maintenant disponibles.")
    print("====================================")


if __name__ == "__main__":
    main()