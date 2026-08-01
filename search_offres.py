import argparse
import os
import re
from datetime import datetime

import psycopg
from psycopg.rows import dict_row


DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "host=127.0.0.1 port=5432 dbname=pmmp_offres user=postgres password=postgres",
)


def mask_database_url(database_url):
    return re.sub(r"password=([^ ]+)", "password=***", database_url)


def get_connection():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def format_amount(value):
    if value is None:
        return "Non trouvé"

    try:
        value = float(value)

        if value.is_integer():
            value = int(value)

        return f"{value:,}".replace(",", " ") + " MAD"

    except Exception:
        return str(value)


def build_query(args):
    sql = """
        SELECT
            offer_key,
            source_ref_consultation,
            source_org_acronyme,
            objet,
            acheteur_public,
            date_limite_remise_plis_text,
            date_limite_remise_plis_ts,
            caution_provisoire_montant,
            estimation_montant,
            categorie,
            procedure_marche,
            document_count,
            niveau_confiance,
            score_donnees
        FROM offres_consolidees
        WHERE 1 = 1
    """

    params = []

    if args.keyword:
        keyword = f"%{args.keyword}%"

        sql += """
            AND (
                objet ILIKE %s
                OR acheteur_public ILIKE %s
                OR categorie ILIKE %s
                OR procedure_marche ILIKE %s
                OR resume ILIKE %s
                OR json_raw::text ILIKE %s
            )
        """

        params.extend([keyword, keyword, keyword, keyword, keyword, keyword])

    if args.max_caution is not None:
        sql += """
            AND caution_provisoire_montant IS NOT NULL
            AND caution_provisoire_montant <= %s
        """
        params.append(args.max_caution)

    if args.min_caution is not None:
        sql += """
            AND caution_provisoire_montant IS NOT NULL
            AND caution_provisoire_montant >= %s
        """
        params.append(args.min_caution)

    if args.max_estimation is not None:
        sql += """
            AND estimation_montant IS NOT NULL
            AND estimation_montant <= %s
        """
        params.append(args.max_estimation)

    if args.min_estimation is not None:
        sql += """
            AND estimation_montant IS NOT NULL
            AND estimation_montant >= %s
        """
        params.append(args.min_estimation)

    if args.future_only:
        sql += """
            AND (
                date_limite_remise_plis_ts IS NULL
                OR date_limite_remise_plis_ts >= NOW()
            )
        """

    if args.confidence:
        sql += """
            AND niveau_confiance = %s
        """
        params.append(args.confidence)

    sql += """
        ORDER BY
            caution_provisoire_montant NULLS LAST,
            estimation_montant NULLS LAST,
            score_donnees DESC
        LIMIT %s
    """

    params.append(args.limit)

    return sql, params


def search_offres(args):
    sql, params = build_query(args)

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()


def print_results(results):
    if not results:
        print()
        print("Aucune offre trouvée avec ces critères.")
        return

    print()
    print("Nombre d'offres trouvées :", len(results))
    print("=" * 80)

    for index, row in enumerate(results, start=1):
        print()
        print(f"OFFRE {index}")
        print("-" * 80)

        print("Clé offre :", row.get("offer_key"))
        print("Référence :", row.get("source_ref_consultation") or "Non trouvée")
        print("Organisme :", row.get("source_org_acronyme") or "Non trouvé")
        print("Objet :", row.get("objet") or "Non trouvé")
        print("Acheteur public :", row.get("acheteur_public") or "Non trouvé")
        print("Date limite :", row.get("date_limite_remise_plis_text") or "Non trouvée")
        print("Caution :", format_amount(row.get("caution_provisoire_montant")))
        print("Estimation :", format_amount(row.get("estimation_montant")))
        print("Catégorie :", row.get("categorie") or "Non trouvée")
        print("Procédure :", row.get("procedure_marche") or "Non trouvée")
        print("Nombre de documents :", row.get("document_count"))
        print("Confiance :", row.get("niveau_confiance"))
        print("Score données :", row.get("score_donnees"))


def main():
    parser = argparse.ArgumentParser(
        description="Moteur de filtrage des appels d'offres PMMP consolidés"
    )

    parser.add_argument(
        "--keyword",
        type=str,
        help="Mot-clé à chercher dans l'objet, acheteur, catégorie, résumé ou JSON",
    )

    parser.add_argument(
        "--max-caution",
        type=float,
        help="Caution maximale en MAD",
    )

    parser.add_argument(
        "--min-caution",
        type=float,
        help="Caution minimale en MAD",
    )

    parser.add_argument(
        "--max-estimation",
        type=float,
        help="Estimation maximale en MAD",
    )

    parser.add_argument(
        "--min-estimation",
        type=float,
        help="Estimation minimale en MAD",
    )

    parser.add_argument(
        "--future-only",
        action="store_true",
        help="Garder seulement les offres non expirées quand la date est connue",
    )

    parser.add_argument(
        "--confidence",
        choices=["faible", "moyen", "eleve"],
        help="Filtrer par niveau de confiance",
    )

    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Nombre maximum de résultats",
    )

    args = parser.parse_args()

    print("Recherche dans offres_consolidees")
    print("Base PostgreSQL :", mask_database_url(DATABASE_URL))

    results = search_offres(args)
    print_results(results)


if __name__ == "__main__":
    main()