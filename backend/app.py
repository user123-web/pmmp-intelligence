import json
import os
import re
import unicodedata
from datetime import datetime
from decimal import Decimal

import psycopg
from flask import Flask, jsonify, request
from flask_cors import CORS
from psycopg.rows import dict_row


DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "host=127.0.0.1 port=5432 dbname=pmmp_offres user=postgres password=postgres",
)

PMMP_BASE_URL = "https://www.marchespublics.gov.ma"

app = Flask(__name__)
CORS(app)


# ============================================================
# OUTILS
# ============================================================

def get_connection():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def clean_text(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def normalize_text(value):
    value = str(value or "")
    value = unicodedata.normalize("NFD", value)
    value = "".join(c for c in value if unicodedata.category(c) != "Mn")
    value = value.lower()
    value = value.replace("’", "'")
    return value


def to_number_or_none(value):
    if value is None:
        return None

    if isinstance(value, Decimal):
        return float(value)

    if isinstance(value, (int, float)):
        return float(value)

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
        return float(number)
    except Exception:
        return None


def make_pmmp_url(url):
    if not url:
        return None

    url = str(url).strip()

    if not url:
        return None

    if url.startswith("http://") or url.startswith("https://"):
        return url

    if url.startswith("/"):
        return PMMP_BASE_URL + url

    return PMMP_BASE_URL + "/" + url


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


def row_to_json(row):
    result = dict(row)
    result["detail_url_full"] = make_pmmp_url(result.get("detail_url"))
    result["dce_url_full"] = make_pmmp_url(result.get("dce_url"))
    return json_safe(result)


def extract_keywords(value):
    value = normalize_text(value)
    tokens = re.findall(r"[a-zA-Z0-9_]{3,}", value)

    stop_words = {
        "les", "des", "une", "pour", "avec", "dans", "sur", "aux",
        "par", "est", "sont", "marche", "marches", "appel", "offres",
        "objet", "mise", "oeuvre", "mode", "lot", "unique", "sans",
    }

    return [token for token in tokens if token not in stop_words]


def domain_terms_from_keyword(keyword):
    keyword_norm = normalize_text(keyword)
    terms = set(extract_keywords(keyword_norm))

    it_terms = {
        "informatique", "logiciel", "systeme", "solution", "plateforme",
        "saas", "supervision", "securite", "cyber", "antivirus",
        "antivirale", "serveur", "serveurs", "poste", "postes",
        "reseau", "reseaux", "digital", "application", "maintenance",
        "cloud", "data", "donnees", "licence", "cybersecurite",
    }

    civil_terms = {
        "genie", "civil", "travaux", "construction", "batiment",
        "route", "voirie", "assainissement", "amenagement", "ouvrage",
        "chantier", "infrastructure",
    }

    energy_terms = {
        "energie", "electricite", "eau", "pompage", "step",
        "station", "transfert", "equipements", "electrique",
    }

    study_terms = {
        "etude", "plan", "amenagement", "gestion", "strategie",
        "schema", "diagnostic", "assistance", "conseil",
    }

    if any(term in keyword_norm for term in [
        "securite", "cyber", "antivirus", "antivirale",
        "logiciel", "saas", "supervision", "informatique", "cloud",
    ]):
        terms.update(it_terms)

    if any(term in keyword_norm for term in [
        "genie civil", "travaux", "construction", "batiment", "route",
    ]):
        terms.update(civil_terms)

    if any(term in keyword_norm for term in [
        "step", "energie", "electricite", "eau", "pompage",
    ]):
        terms.update(energy_terms)

    if any(term in keyword_norm for term in [
        "etude", "amenagement", "gestion", "plan",
    ]):
        terms.update(study_terms)

    return terms


def row_search_text(row):
    parts = [
        row.get("objet"),
        row.get("acheteur_public"),
        row.get("categorie"),
        row.get("procedure_marche"),
        row.get("lieu_execution"),
        row.get("resume"),
    ]

    raw = row.get("json_raw")

    if raw:
        try:
            parts.append(json.dumps(raw, ensure_ascii=False))
        except Exception:
            parts.append(str(raw))

    return normalize_text(" ".join(clean_text(part) for part in parts if part))


# ============================================================
# TABLES PROFIL / NOTIFICATIONS
# ============================================================

def init_extra_tables():
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_preferences (
                    id INTEGER PRIMARY KEY DEFAULT 1,
                    keywords TEXT,
                    region TEXT DEFAULT '',
                    max_caution NUMERIC,
                    max_estimation NUMERIC,
                    category TEXT DEFAULT 'Toutes',
                    procedure_marche TEXT DEFAULT 'Toutes',
                    confidence TEXT DEFAULT 'Tous',
                    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMP NOT NULL DEFAULT NOW()
                )
                """
            )

            cur.execute(
                """
                ALTER TABLE user_preferences
                ADD COLUMN IF NOT EXISTS region TEXT DEFAULT ''
                """
            )

            cur.execute(
                """
                INSERT INTO user_preferences (
                    id,
                    keywords,
                    region,
                    max_caution,
                    max_estimation,
                    category,
                    procedure_marche,
                    confidence
                )
                VALUES (
                    1,
                    'sécurité, logiciel, SaaS, supervision, informatique',
                    '',
                    200000,
                    NULL,
                    'Toutes',
                    'Toutes',
                    'Tous'
                )
                ON CONFLICT (id) DO NOTHING
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS seen_offres (
                    offer_key TEXT PRIMARY KEY,
                    seen_at TIMESTAMP NOT NULL DEFAULT NOW()
                )
                """
            )

        conn.commit()


def get_preferences():
    init_extra_tables()

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT *
                FROM user_preferences
                WHERE id = 1
                """
            )
            return cur.fetchone()


def save_preferences(data):
    init_extra_tables()

    keywords = clean_text(data.get("keywords"))
    region = clean_text(data.get("region"))
    max_caution = to_number_or_none(data.get("max_caution"))
    max_estimation = to_number_or_none(data.get("max_estimation"))
    category = clean_text(data.get("category")) or "Toutes"
    procedure_marche = clean_text(data.get("procedure_marche")) or "Toutes"
    confidence = clean_text(data.get("confidence")) or "Tous"

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO user_preferences (
                    id,
                    keywords,
                    region,
                    max_caution,
                    max_estimation,
                    category,
                    procedure_marche,
                    confidence,
                    updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())
                ON CONFLICT (id)
                DO UPDATE SET
                    keywords = EXCLUDED.keywords,
                    region = EXCLUDED.region,
                    max_caution = EXCLUDED.max_caution,
                    max_estimation = EXCLUDED.max_estimation,
                    category = EXCLUDED.category,
                    procedure_marche = EXCLUDED.procedure_marche,
                    confidence = EXCLUDED.confidence,
                    updated_at = NOW()
                """,
                (
                    1,
                    keywords,
                    region,
                    max_caution,
                    max_estimation,
                    category,
                    procedure_marche,
                    confidence,
                ),
            )

        conn.commit()

    return get_preferences()


# ============================================================
# SQL OFFRES
# ============================================================

BASE_SELECT = """
    SELECT
        id,
        offer_key,
        source_ref_consultation,
        source_org_acronyme,

        detail_url,
        dce_url,

        reference,
        objet,
        acheteur_public,
        date_limite_remise_plis_text,
        date_limite_remise_plis_ts,
        caution_provisoire_text,
        caution_provisoire_montant,
        estimation_text,
        estimation_montant,
        categorie,
        procedure_marche,
        lieu_execution,
        delai_execution,
        validite_offres,
        visite_lieux,
        resume,
        niveau_confiance,
        score_donnees,
        document_count,
        file_names,
        json_raw
    FROM offres_consolidees
"""


def build_direct_query(filters):
    sql = BASE_SELECT + """
        WHERE 1 = 1
    """

    params = []

    keyword = filters.get("keyword")
    region = filters.get("region")
    date_from = filters.get("date_from")
    date_to = filters.get("date_to")

    max_caution = filters.get("max_caution")
    max_estimation = filters.get("max_estimation")
    category = filters.get("category")
    procedure = filters.get("procedure")
    confidence = filters.get("confidence")
    future_only = filters.get("future_only")
    limit = filters.get("limit") or 20

    if keyword:
        like_keyword = f"%{keyword}%"

        sql += """
            AND (
                objet ILIKE %s
                OR acheteur_public ILIKE %s
                OR categorie ILIKE %s
                OR procedure_marche ILIKE %s
                OR lieu_execution ILIKE %s
                OR resume ILIKE %s
                OR json_raw::text ILIKE %s
            )
        """

        params.extend([
            like_keyword,
            like_keyword,
            like_keyword,
            like_keyword,
            like_keyword,
            like_keyword,
            like_keyword,
        ])

    if region:
        like_region = f"%{region}%"

        sql += """
            AND (
                lieu_execution ILIKE %s
                OR objet ILIKE %s
                OR acheteur_public ILIKE %s
                OR resume ILIKE %s
                OR json_raw::text ILIKE %s
            )
        """

        params.extend([
            like_region,
            like_region,
            like_region,
            like_region,
            like_region,
        ])

    if max_caution is not None:
        sql += """
            AND caution_provisoire_montant IS NOT NULL
            AND caution_provisoire_montant <= %s
        """
        params.append(max_caution)

    if max_estimation is not None:
        sql += """
            AND estimation_montant IS NOT NULL
            AND estimation_montant <= %s
        """
        params.append(max_estimation)

    if category and category != "Toutes":
        sql += " AND categorie = %s "
        params.append(category)

    if procedure and procedure != "Toutes":
        sql += " AND procedure_marche = %s "
        params.append(procedure)

    if confidence and confidence != "Tous":
        sql += " AND niveau_confiance = %s "
        params.append(confidence)

    if date_from:
        sql += """
            AND date_limite_remise_plis_ts IS NOT NULL
            AND date_limite_remise_plis_ts >= %s::date
        """
        params.append(date_from)

    if date_to:
        sql += """
            AND date_limite_remise_plis_ts IS NOT NULL
            AND date_limite_remise_plis_ts < (%s::date + INTERVAL '1 day')
        """
        params.append(date_to)

    if future_only:
        sql += """
            AND (
                date_limite_remise_plis_ts IS NULL
                OR date_limite_remise_plis_ts >= NOW()
            )
        """

    sql += """
        ORDER BY
            caution_provisoire_montant NULLS LAST,
            estimation_montant NULLS LAST,
            score_donnees DESC,
            id DESC
        LIMIT %s
    """

    params.append(limit)

    return sql, params


def fetch_direct_offres(filters):
    sql, params = build_direct_query(filters)

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()


def fetch_all_for_recommendations(limit=500):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                BASE_SELECT
                + """
                ORDER BY score_donnees DESC, id DESC
                LIMIT %s
                """,
                (limit,),
            )

            return cur.fetchall()


# ============================================================
# SCORE INTELLIGENT
# ============================================================

def score_offer_against_profile(row, filters, direct_rows=None):
    if direct_rows is None:
        direct_rows = []

    keyword = filters.get("keyword")
    region = filters.get("region")
    max_caution = filters.get("max_caution")
    max_estimation = filters.get("max_estimation")
    category = filters.get("category")
    procedure = filters.get("procedure")
    confidence = filters.get("confidence")

    score = 0
    reasons = []

    text = row_search_text(row)

    searched_terms = set()

    if keyword:
        for part in str(keyword).split(","):
            searched_terms.update(domain_terms_from_keyword(part))

    if region:
        searched_terms.add(normalize_text(region))

        if normalize_text(region) in text:
            score += 4
            reasons.append(f"Région proche ou détectée : {region}")

    if category and category != "Toutes":
        searched_terms.add(normalize_text(category))

    if procedure and procedure != "Toutes":
        searched_terms.add(normalize_text(procedure))

    for direct in direct_rows:
        searched_terms.update(extract_keywords(direct.get("objet")))

        if direct.get("categorie"):
            searched_terms.add(normalize_text(direct.get("categorie")))

        if direct.get("procedure_marche"):
            searched_terms.add(normalize_text(direct.get("procedure_marche")))

    matched_terms = []

    for term in searched_terms:
        term = normalize_text(term)

        if len(term) < 3:
            continue

        if term in text:
            matched_terms.append(term)

    matched_terms = sorted(set(matched_terms))

    if matched_terms:
        score += min(len(matched_terms), 8) * 2
        reasons.append("Domaine proche : " + ", ".join(matched_terms[:6]))

    if category and category != "Toutes" and normalize_text(row.get("categorie")) == normalize_text(category):
        score += 3
        reasons.append("Même catégorie que votre profil")

    if procedure and procedure != "Toutes" and normalize_text(row.get("procedure_marche")) == normalize_text(procedure):
        score += 2
        reasons.append("Même procédure que votre profil")

    caution = to_number_or_none(row.get("caution_provisoire_montant"))

    if max_caution is not None:
        if caution is None:
            score += 1
            reasons.append("Caution non trouvée : marché à vérifier manuellement")

        elif caution <= max_caution:
            score += 4
            reasons.append("Caution compatible avec votre seuil")

        elif caution <= max_caution * 1.5:
            score += 3
            reasons.append("Caution légèrement supérieure, mais proche")

        elif caution <= max_caution * 5 and matched_terms:
            score += 2
            reasons.append("Caution supérieure, mais domaine très proche")

    estimation = to_number_or_none(row.get("estimation_montant"))

    if max_estimation is not None and estimation is not None and estimation <= max_estimation:
        score += 2
        reasons.append("Estimation compatible avec votre seuil")

    if confidence and confidence != "Tous" and row.get("niveau_confiance") == confidence:
        score += 2
        reasons.append("Niveau de confiance correspondant")

    if row.get("niveau_confiance") == "eleve":
        score += 2

    elif row.get("niveau_confiance") == "moyen":
        score += 1

    if not reasons:
        return None

    if score < 3:
        return None

    return {
        "offer": row_to_json(row),
        "score": score,
        "reasons": reasons,
    }


def build_recommendations(filters, direct_rows, limit=5):
    all_rows = fetch_all_for_recommendations()
    direct_keys = {row["offer_key"] for row in direct_rows}

    recommendations = []

    for row in all_rows:
        if row["offer_key"] in direct_keys:
            continue

        if filters.get("future_only") and row.get("date_limite_remise_plis_ts") is not None:
            if row["date_limite_remise_plis_ts"] < datetime.now():
                continue

        item = score_offer_against_profile(row, filters, direct_rows)

        if item:
            recommendations.append(item)

    recommendations.sort(key=lambda item: item["score"], reverse=True)

    return recommendations[:limit]


def preferences_to_filters(preferences):
    return {
        "keyword": preferences.get("keywords"),
        "region": preferences.get("region"),
        "date_from": None,
        "date_to": None,
        "max_caution": to_number_or_none(preferences.get("max_caution")),
        "max_estimation": to_number_or_none(preferences.get("max_estimation")),
        "category": preferences.get("category") or "Toutes",
        "procedure": preferences.get("procedure_marche") or "Toutes",
        "confidence": preferences.get("confidence") or "Tous",
        "future_only": True,
        "limit": 20,
    }


def fetch_interesting_unseen_notifications(limit=10):
    init_extra_tables()

    preferences = get_preferences()
    filters = preferences_to_filters(preferences)

    all_rows = fetch_all_for_recommendations(limit=500)

    notifications = []

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT offer_key FROM seen_offres")
            seen_keys = {row["offer_key"] for row in cur.fetchall()}

    for row in all_rows:
        if row["offer_key"] in seen_keys:
            continue

        if filters.get("future_only") and row.get("date_limite_remise_plis_ts") is not None:
            if row["date_limite_remise_plis_ts"] < datetime.now():
                continue

        item = score_offer_against_profile(row, filters)

        if item:
            notifications.append(item)

    notifications.sort(key=lambda item: item["score"], reverse=True)

    return notifications[:limit]


# ============================================================
# ROUTES API
# ============================================================

@app.route("/api/health", methods=["GET"])
def health():
    try:
        init_extra_tables()

        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS count FROM offres_consolidees")
                row = cur.fetchone()

        return jsonify({
            "status": "ok",
            "database": "connected",
            "offres_count": row["count"],
        })

    except Exception as exc:
        return jsonify({
            "status": "error",
            "message": str(exc),
        }), 500


@app.route("/api/options", methods=["GET"])
def options():
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT DISTINCT categorie
                    FROM offres_consolidees
                    WHERE categorie IS NOT NULL AND categorie <> ''
                    ORDER BY categorie
                    """
                )
                categories = [row["categorie"] for row in cur.fetchall()]

                cur.execute(
                    """
                    SELECT DISTINCT procedure_marche
                    FROM offres_consolidees
                    WHERE procedure_marche IS NOT NULL AND procedure_marche <> ''
                    ORDER BY procedure_marche
                    """
                )
                procedures = [row["procedure_marche"] for row in cur.fetchall()]

                cur.execute(
                    """
                    SELECT DISTINCT niveau_confiance
                    FROM offres_consolidees
                    WHERE niveau_confiance IS NOT NULL AND niveau_confiance <> ''
                    ORDER BY niveau_confiance
                    """
                )
                confidences = [row["niveau_confiance"] for row in cur.fetchall()]

        return jsonify({
            "categories": categories,
            "procedures": procedures,
            "confidences": confidences,
        })

    except Exception as exc:
        return jsonify({
            "status": "error",
            "message": str(exc),
        }), 500


@app.route("/api/preferences", methods=["GET", "POST"])
def preferences():
    try:
        if request.method == "GET":
            preferences_row = get_preferences()

            return jsonify({
                "preferences": json_safe(dict(preferences_row)),
            })

        data = request.get_json(force=True) or {}
        preferences_row = save_preferences(data)

        return jsonify({
            "status": "ok",
            "preferences": json_safe(dict(preferences_row)),
        })

    except Exception as exc:
        return jsonify({
            "status": "error",
            "message": str(exc),
        }), 500


@app.route("/api/offres", methods=["GET"])
def offres():
    try:
        filters = {
            "keyword": request.args.get("keyword") or None,
            "region": request.args.get("region") or None,
            "date_from": request.args.get("date_from") or None,
            "date_to": request.args.get("date_to") or None,

            "max_caution": to_number_or_none(request.args.get("max_caution")),
            "max_estimation": to_number_or_none(request.args.get("max_estimation")),
            "category": request.args.get("category") or "Toutes",
            "procedure": request.args.get("procedure") or "Toutes",
            "confidence": request.args.get("confidence") or "Tous",
            "future_only": request.args.get("future_only") == "true",
            "limit": int(request.args.get("limit") or 20),
        }

        direct_rows = fetch_direct_offres(filters)
        recommendations = build_recommendations(filters, direct_rows, limit=5)

        return jsonify({
            "filters": filters,
            "direct_count": len(direct_rows),
            "recommendation_count": len(recommendations),
            "direct_results": [row_to_json(row) for row in direct_rows],
            "recommendations": recommendations,
        })

    except Exception as exc:
        return jsonify({
            "status": "error",
            "message": str(exc),
        }), 500


@app.route("/api/notifications", methods=["GET"])
def notifications():
    try:
        limit = int(request.args.get("limit") or 10)
        notifications_rows = fetch_interesting_unseen_notifications(limit=limit)

        return jsonify({
            "count": len(notifications_rows),
            "notifications": notifications_rows,
        })

    except Exception as exc:
        return jsonify({
            "status": "error",
            "message": str(exc),
        }), 500


@app.route("/api/mark-seen", methods=["POST"])
def mark_seen():
    try:
        data = request.get_json(force=True) or {}
        offer_key = clean_text(data.get("offer_key"))

        if not offer_key:
            return jsonify({
                "status": "error",
                "message": "offer_key manquant",
            }), 400

        init_extra_tables()

        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO seen_offres (offer_key, seen_at)
                    VALUES (%s, NOW())
                    ON CONFLICT (offer_key)
                    DO UPDATE SET seen_at = NOW()
                    """,
                    (offer_key,),
                )

            conn.commit()

        return jsonify({
            "status": "ok",
            "offer_key": offer_key,
        })

    except Exception as exc:
        return jsonify({
            "status": "error",
            "message": str(exc),
        }), 500


@app.route("/api/dashboard", methods=["GET"])
def dashboard():
    try:
        init_extra_tables()

        notifications_rows = fetch_interesting_unseen_notifications(limit=20)

        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS count FROM offres_consolidees")
                total_offres = cur.fetchone()["count"]

                cur.execute(
                    """
                    SELECT COUNT(*) AS count
                    FROM offres_consolidees
                    WHERE caution_provisoire_montant IS NOT NULL
                    AND caution_provisoire_montant <= 200000
                    """
                )
                low_caution_count = cur.fetchone()["count"]

                cur.execute(
                    """
                    SELECT COUNT(*) AS count
                    FROM offres_consolidees
                    WHERE date_limite_remise_plis_ts IS NULL
                    OR date_limite_remise_plis_ts >= NOW()
                    """
                )
                active_count = cur.fetchone()["count"]

                cur.execute("SELECT COUNT(*) AS count FROM seen_offres")
                seen_count = cur.fetchone()["count"]

        return jsonify({
            "total_offres": total_offres,
            "active_offres": active_count,
            "low_caution_count": low_caution_count,
            "seen_count": seen_count,
            "interesting_notifications_count": len(notifications_rows),
            "top_notifications": notifications_rows[:5],
        })

    except Exception as exc:
        return jsonify({
            "status": "error",
            "message": str(exc),
        }), 500


if __name__ == "__main__":
    init_extra_tables()

    app.run(
        host="127.0.0.1",
        port=5000,
        debug=True,
    )