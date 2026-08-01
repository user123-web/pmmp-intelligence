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


# ============================================================
# CONFIGURATION
# ============================================================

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
        "objet", "mise", "oeuvre", "mode", "lot", "unique",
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
    }

    civil_terms = {
        "genie", "civil", "travaux", "construction", "batiment",
        "route", "voirie", "assainissement", "amenagement", "ouvrage",
    }

    energy_terms = {
        "energie", "electricite", "eau", "pompage", "step",
        "station", "transfert", "equipements",
    }

    study_terms = {
        "etude", "plan", "amenagement", "gestion", "strategie",
        "schema", "diagnostic",
    }

    if any(term in keyword_norm for term in ["securite", "cyber", "antivirus", "logiciel", "saas", "supervision", "informatique"]):
        terms.update(it_terms)

    if any(term in keyword_norm for term in ["genie civil", "travaux", "construction", "batiment", "route"]):
        terms.update(civil_terms)

    if any(term in keyword_norm for term in ["step", "energie", "electricite", "eau", "pompage"]):
        terms.update(energy_terms)

    if any(term in keyword_norm for term in ["etude", "amenagement", "gestion", "plan"]):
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
# REQUÊTE SQL DES OFFRES DIRECTES
# ============================================================

def build_direct_query(filters):
    sql = """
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
        WHERE 1 = 1
    """

    params = []

    keyword = filters.get("keyword")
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
            rows = cur.fetchall()

    return rows


def fetch_all_for_recommendations():
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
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
                ORDER BY score_donnees DESC, id DESC
                LIMIT 300
                """
            )

            return cur.fetchall()


# ============================================================
# RECOMMANDATIONS
# ============================================================

def score_recommendation(row, filters, direct_rows):
    keyword = filters.get("keyword")
    max_caution = filters.get("max_caution")
    category = filters.get("category")
    procedure = filters.get("procedure")

    score = 0
    reasons = []

    text = row_search_text(row)

    searched_terms = set()

    if keyword:
        searched_terms.update(domain_terms_from_keyword(keyword))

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

    if matched_terms:
        score += min(len(matched_terms), 6) * 2
        shown_terms = ", ".join(sorted(set(matched_terms))[:5])
        reasons.append(f"Domaine proche : {shown_terms}")

    if category and category != "Toutes" and normalize_text(row.get("categorie")) == normalize_text(category):
        score += 3
        reasons.append("Même catégorie que le filtre choisi")

    if procedure and procedure != "Toutes" and normalize_text(row.get("procedure_marche")) == normalize_text(procedure):
        score += 2
        reasons.append("Même procédure que le filtre choisi")

    caution = to_number_or_none(row.get("caution_provisoire_montant"))

    if max_caution is not None:
        if caution is None:
            score += 1
            reasons.append("Caution non trouvée : marché à vérifier manuellement")

        elif caution <= max_caution:
            score += 4
            reasons.append("Respecte aussi la caution demandée")

        elif caution <= max_caution * 5:
            score += 3
            reasons.append("Caution plus élevée que le seuil, mais proche à comparer")

        elif matched_terms:
            score += 1
            reasons.append("Caution plus élevée, mais domaine proche")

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

        item = score_recommendation(row, filters, direct_rows)

        if item:
            recommendations.append(item)

    recommendations.sort(key=lambda item: item["score"], reverse=True)

    return recommendations[:limit]


# ============================================================
# ROUTES API
# ============================================================

@app.route("/api/health", methods=["GET"])
def health():
    try:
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


@app.route("/api/offres", methods=["GET"])
def offres():
    try:
        filters = {
            "keyword": request.args.get("keyword") or None,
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


# ============================================================
# LANCEMENT
# ============================================================

if __name__ == "__main__":
    app.run(
        host="127.0.0.1",
        port=5000,
        debug=True,
    )