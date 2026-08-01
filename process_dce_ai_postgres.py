import hashlib
import json
import os
import re
import tempfile
import unicodedata
import zipfile
from datetime import datetime
from pathlib import Path

import ollama
import psycopg
from psycopg.types.json import Jsonb

from pypdf import PdfReader
from docx import Document
from openpyxl import load_workbook


# ============================================================
# CONFIGURATION
# ============================================================

DATA_DIR = Path("data_pmmp")
FILES_DIR = DATA_DIR / "files"

RESULT_FILE = DATA_DIR / "offres_5.jsonl"
HISTORY_FILE = DATA_DIR / "downloaded_offers_history.json"

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "host=localhost port=5432 dbname=pmmp_offres user=postgres password=postgres",
)

AI_MODEL = os.getenv("AI_MODEL", "qwen2.5:7b-instruct")

# On limite le texte envoyé au modèle local.
MAX_TEXT_CHARS = 12000

# On ignore les fichiers trop petits.
MIN_TEXT_CHARS = 300

IGNORE_FILE_NAMES = {
    "debug_page.html",
    ".rels",
    "theme1.xml",
    "thememanager.xml",
    "[content_types].xml",
}


# ============================================================
# PARTIE 1 : OUTILS TEXTE
# ============================================================

def clean_text(text):
    return re.sub(r"\s+", " ", text or "").strip()


def normalize_for_search(text):
    text = text or ""
    text = unicodedata.normalize("NFD", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    text = text.lower()
    text = text.replace("’", "'")
    return text


def file_hash(file_path):
    path = Path(file_path)
    sha = hashlib.sha256()

    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            sha.update(chunk)

    return sha.hexdigest()


def is_noise_file(file_path):
    """
    Ignore les fichiers internes Office qui ne sont pas de vrais documents DCE.
    Exemple : .rels, theme1.xml, themeManager.xml, [Content_Types].xml.
    """

    path = Path(file_path)
    name = path.name.lower()
    suffix = path.suffix.lower()
    parts = [part.lower() for part in path.parts]

    if name in IGNORE_FILE_NAMES:
        return True

    if name.endswith(".rels"):
        return True

    if suffix == ".xml":
        return True

    noisy_folders = {
        "_rels",
        "docprops",
        "theme",
        "metadata",
        "customxml",
    }

    if any(part in noisy_folders for part in parts):
        return True

    return False


# ============================================================
# PARTIE 2 : LECTURE DES FICHIERS
# ============================================================

def read_pdf(file_path):
    text_parts = []

    try:
        reader = PdfReader(str(file_path))

        for page_index, page in enumerate(reader.pages, start=1):
            page_text = page.extract_text() or ""

            if page_text.strip():
                text_parts.append(f"\n--- PAGE {page_index} ---\n{page_text}")

    except Exception as e:
        print("Erreur lecture PDF :", file_path)
        print("Erreur :", e)
        return ""

    return "\n".join(text_parts)


def read_docx(file_path):
    text_parts = []

    try:
        doc = Document(str(file_path))

        for paragraph in doc.paragraphs:
            if paragraph.text.strip():
                text_parts.append(paragraph.text)

        for table in doc.tables:
            for row in table.rows:
                cells = []

                for cell in row.cells:
                    value = cell.text.strip()
                    if value:
                        cells.append(value)

                if cells:
                    text_parts.append(" | ".join(cells))

    except Exception as e:
        print("Erreur lecture DOCX :", file_path)
        print("Erreur :", e)

    return "\n".join(text_parts)


def read_xlsx(file_path):
    text_parts = []

    try:
        path = Path(file_path)

        with path.open("rb") as f:
            workbook = load_workbook(f, data_only=True)

        for sheet in workbook.worksheets:
            text_parts.append(f"\n--- FEUILLE {sheet.title} ---")

            for row in sheet.iter_rows(values_only=True):
                values = []

                for cell in row:
                    if cell is None:
                        continue

                    value = str(cell).strip()

                    if value:
                        values.append(value)

                if values:
                    text_parts.append(" | ".join(values))

    except Exception as e:
        print("Erreur lecture XLSX :", file_path)
        print("Erreur :", e)

    return "\n".join(text_parts)


def read_text_file(file_path):
    path = Path(file_path)

    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        try:
            return path.read_text(encoding="latin-1", errors="ignore")
        except Exception as e:
            print("Erreur lecture fichier texte :", file_path)
            print("Erreur :", e)
            return ""


def detect_file_kind(file_path):
    """
    Détecte le vrai type du fichier, même s'il n'a pas d'extension.
    """

    path = Path(file_path)
    suffix = path.suffix.lower()

    if is_noise_file(path):
        return "unknown"

    if suffix == ".pdf":
        return "pdf"

    if suffix == ".docx":
        return "docx"

    if suffix == ".xlsx":
        return "xlsx"

    if suffix in [".xml", ".rels"]:
        return "unknown"

    if suffix in [".txt", ".html", ".htm", ".csv", ".doc"]:
        return "text"

    try:
        with path.open("rb") as f:
            header = f.read(8)

        if header.startswith(b"%PDF"):
            return "pdf"

        if header.startswith(b"PK"):
            try:
                with zipfile.ZipFile(path, "r") as z:
                    names = z.namelist()

                    if any(name.startswith("word/") for name in names):
                        return "docx"

                    if any(name.startswith("xl/") for name in names):
                        return "xlsx"

                    return "zip"

            except Exception:
                return "unknown"

    except Exception:
        return "unknown"

    return "unknown"


def read_zip_file(file_path):
    """
    Lit une archive ZIP, même si elle n'a pas l'extension .zip.
    """

    path = Path(file_path)
    text_parts = []

    try:
        with zipfile.ZipFile(path, "r") as zip_ref:
            members = zip_ref.infolist()

            print("Archive ZIP détectée :", path)
            print("Fichiers dans le ZIP :", len(members))

            with tempfile.TemporaryDirectory() as temp_dir:
                temp_dir = Path(temp_dir)

                for member in members:
                    if member.is_dir():
                        continue

                    original_name = Path(member.filename).name

                    if not original_name:
                        continue

                    temp_file = temp_dir / original_name

                    try:
                        with zip_ref.open(member) as source:
                            temp_file.write_bytes(source.read())
                    except Exception as e:
                        print("Impossible d'extraire le fichier du ZIP :", original_name)
                        print("Erreur :", e)
                        continue

                    if is_noise_file(temp_file):
                        print("Fichier interne ignoré :", original_name)
                        continue

                    kind = detect_file_kind(temp_file)

                    if kind not in ["pdf", "docx", "xlsx", "text"]:
                        print("Fichier interne ignoré :", original_name, "| type :", kind)
                        continue

                    print("Fichier interne lu :", original_name, "| type :", kind)

                    extracted_text = extract_text_from_file(temp_file)

                    if extracted_text.strip():
                        text_parts.append(
                            f"\n\n===== FICHIER INTERNE : {original_name} =====\n\n"
                            + extracted_text
                        )

    except Exception as e:
        print("Erreur lecture ZIP :", path)
        print("Erreur :", e)

    return "\n".join(text_parts)


def extract_text_from_file(file_path):
    path = Path(file_path)

    if is_noise_file(path):
        return ""

    file_kind = detect_file_kind(path)

    if file_kind == "pdf":
        return read_pdf(path)

    if file_kind == "docx":
        return read_docx(path)

    if file_kind == "xlsx":
        return read_xlsx(path)

    if file_kind == "text":
        return read_text_file(path)

    if file_kind == "zip":
        return read_zip_file(path)

    print("Type de fichier ignoré :", path, "| type détecté :", file_kind)
    return ""


def build_relevant_text(full_text):
    """
    Réduit le texte envoyé au modèle IA.
    """

    if not full_text:
        return ""

    lines = [line.strip() for line in full_text.splitlines() if line.strip()]

    keywords = [
        "date limite",
        "remise des plis",
        "ouverture des plis",
        "caution",
        "cautionnement",
        "provisoire",
        "estimation",
        "montant",
        "budget",
        "objet",
        "acheteur",
        "maître d'ouvrage",
        "maitre d'ouvrage",
        "lieu d'exécution",
        "lieu d’exécution",
        "lieu d'execution",
        "délai",
        "delai",
        "exécution",
        "execution",
        "règlement",
        "reglement",
        "critère",
        "critere",
        "pièces",
        "pieces",
        "lot",
        "lots",
        "visite des lieux",
        "validité des offres",
        "validite des offres",
        "mémoire technique",
        "memoire technique",
        "bordereau",
        "prix",
        "cps",
        "rc",
        "appel d'offres",
        "appel d’offres",
        "appel d offres",
    ]

    selected_indexes = set()

    for index, line in enumerate(lines):
        line_lower = normalize_for_search(line)

        if any(keyword in line_lower for keyword in keywords):
            start = max(0, index - 4)
            end = min(len(lines), index + 5)

            for nearby_index in range(start, end):
                selected_indexes.add(nearby_index)

    # On ajoute les premières lignes aussi, mais sans duplication.
    intro_indexes = set(range(min(120, len(lines))))
    final_indexes = sorted(intro_indexes | selected_indexes)

    final_text = "\n".join(lines[i] for i in final_indexes)

    if not final_text.strip():
        final_text = full_text[:MAX_TEXT_CHARS]

    if len(final_text) > MAX_TEXT_CHARS:
        final_text = final_text[:MAX_TEXT_CHARS]

    return final_text


# ============================================================
# PARTIE 3 : MÉTADONNÉES DU SCRAPER
# ============================================================

def load_jsonl_items(file_path):
    path = Path(file_path)

    if not path.exists():
        return []

    items = []

    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue

        try:
            items.append(json.loads(line))
        except Exception:
            continue

    return items


def load_json_file(file_path):
    path = Path(file_path)

    if not path.exists():
        return {}

    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def path_key(file_path):
    try:
        return str(Path(file_path).resolve())
    except Exception:
        return str(file_path)


def load_offer_metadata_by_file():
    """
    Charge les métadonnées récupérées par le scraper.
    """

    metadata_by_file = {}

    result_items = load_jsonl_items(RESULT_FILE)

    for item in result_items:
        files = item.get("files", [])

        for file in files:
            metadata_by_file[path_key(file)] = {
                "source_ref_consultation": item.get("ref_consultation"),
                "source_org_acronyme": item.get("org_acronyme"),
                "detail_url": item.get("detail_url"),
                "dce_url": item.get("dce_url"),
                "objet_scraper": item.get("objet"),
                "acheteur_scraper": item.get("acheteur"),
                "date_limite_scraper": item.get("date_limite"),
            }

    history = load_json_file(HISTORY_FILE)

    for key, item in history.items():
        files = item.get("files", [])

        for file in files:
            metadata_by_file.setdefault(
                path_key(file),
                {
                    "source_ref_consultation": item.get("ref"),
                    "source_org_acronyme": item.get("org"),
                    "detail_url": item.get("detail_url"),
                    "dce_url": item.get("dce_url"),
                    "objet_scraper": item.get("objet"),
                    "acheteur_scraper": item.get("acheteur"),
                    "date_limite_scraper": item.get("date_limite"),
                },
            )

    return metadata_by_file


def find_metadata_for_file(file_path, metadata_by_file):
    return metadata_by_file.get(path_key(file_path), {})


# ============================================================
# PARTIE 4 : BASE DE DONNÉES POSTGRESQL
# ============================================================

def mask_database_url(database_url):
    return re.sub(r"password=([^ ]+)", "password=***", database_url)


def get_connection():
    return psycopg.connect(DATABASE_URL)


def init_database():
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS documents_analyses (
                    id SERIAL PRIMARY KEY,

                    file_path TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    file_hash TEXT NOT NULL UNIQUE,
                    processed_at TIMESTAMP NOT NULL DEFAULT NOW(),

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

                    json_raw JSONB NOT NULL
                )
                """
            )

            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_documents_date_limite_ts
                ON documents_analyses (date_limite_remise_plis_ts)
                """
            )

            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_documents_caution_montant
                ON documents_analyses (caution_provisoire_montant)
                """
            )

            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_documents_estimation_montant
                ON documents_analyses (estimation_montant)
                """
            )

            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_documents_acheteur
                ON documents_analyses (acheteur_public)
                """
            )

            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_documents_json_raw
                ON documents_analyses USING GIN (json_raw)
                """
            )

        conn.commit()


def is_file_already_processed(hash_value):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id
                FROM documents_analyses
                WHERE file_hash = %s
                LIMIT 1
                """,
                (hash_value,),
            )

            row = cur.fetchone()

    return row is not None


def parse_iso_datetime(value):
    if not value:
        return None

    value = str(value).strip()

    try:
        value = value.replace("Z", "")
        return datetime.fromisoformat(value)
    except Exception:
        return None


def as_list(value):
    if isinstance(value, list):
        return value

    if value is None:
        return []

    return [value]


def to_number_or_none(value):
    """
    Convertit un montant texte en nombre.

    Exemples :
    "20.000,00 DH" => 20000
    "84 000,00 Dhs" => 84000
    "4 200 000,00 Dhs TTC" => 4200000
    """

    if value is None:
        return None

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

    # Cas français/marocain : 20.000,00
    if "." in number and "," in number:
        if number.rfind(",") > number.rfind("."):
            number = number.replace(".", "")
            number = number.replace(",", ".")
        else:
            number = number.replace(",", "")

    # Cas : 84000,00
    elif "," in number:
        number = number.replace(",", ".")

    # Cas : 20.000 signifie souvent 20000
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


def save_extraction_to_database(file_path, hash_value, metadata, data):
    path = Path(file_path)

    date_text = data.get("date_limite_remise_plis_text") or metadata.get("date_limite_scraper")
    date_ts = parse_iso_datetime(data.get("date_limite_remise_plis_iso"))

    objet = data.get("objet") or metadata.get("objet_scraper")
    acheteur = data.get("acheteur_public") or metadata.get("acheteur_scraper")

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO documents_analyses (
                    file_path,
                    file_name,
                    file_hash,
                    processed_at,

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
                    caution_provisoire_devise,

                    estimation_text,
                    estimation_montant,
                    estimation_devise,

                    budget_text,
                    budget_montant,
                    budget_devise,

                    lieu_execution,
                    procedure_marche,
                    categorie,
                    delai_execution,
                    validite_offres,
                    visite_lieux,

                    lots,
                    pieces_demandees,
                    criteres_attribution,
                    exigences_techniques,
                    mots_cles,
                    preuves,

                    resume,
                    niveau_confiance,

                    json_raw
                )
                VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s,
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s,
                    %s, %s,
                    %s
                )
                ON CONFLICT (file_hash)
                DO UPDATE SET
                    file_path = EXCLUDED.file_path,
                    file_name = EXCLUDED.file_name,
                    processed_at = EXCLUDED.processed_at,

                    source_ref_consultation = EXCLUDED.source_ref_consultation,
                    source_org_acronyme = EXCLUDED.source_org_acronyme,
                    detail_url = EXCLUDED.detail_url,
                    dce_url = EXCLUDED.dce_url,

                    reference = EXCLUDED.reference,
                    objet = EXCLUDED.objet,
                    acheteur_public = EXCLUDED.acheteur_public,

                    date_limite_remise_plis_text = EXCLUDED.date_limite_remise_plis_text,
                    date_limite_remise_plis_ts = EXCLUDED.date_limite_remise_plis_ts,

                    caution_provisoire_text = EXCLUDED.caution_provisoire_text,
                    caution_provisoire_montant = EXCLUDED.caution_provisoire_montant,
                    caution_provisoire_devise = EXCLUDED.caution_provisoire_devise,

                    estimation_text = EXCLUDED.estimation_text,
                    estimation_montant = EXCLUDED.estimation_montant,
                    estimation_devise = EXCLUDED.estimation_devise,

                    budget_text = EXCLUDED.budget_text,
                    budget_montant = EXCLUDED.budget_montant,
                    budget_devise = EXCLUDED.budget_devise,

                    lieu_execution = EXCLUDED.lieu_execution,
                    procedure_marche = EXCLUDED.procedure_marche,
                    categorie = EXCLUDED.categorie,
                    delai_execution = EXCLUDED.delai_execution,
                    validite_offres = EXCLUDED.validite_offres,
                    visite_lieux = EXCLUDED.visite_lieux,

                    lots = EXCLUDED.lots,
                    pieces_demandees = EXCLUDED.pieces_demandees,
                    criteres_attribution = EXCLUDED.criteres_attribution,
                    exigences_techniques = EXCLUDED.exigences_techniques,
                    mots_cles = EXCLUDED.mots_cles,
                    preuves = EXCLUDED.preuves,

                    resume = EXCLUDED.resume,
                    niveau_confiance = EXCLUDED.niveau_confiance,

                    json_raw = EXCLUDED.json_raw
                """,
                (
                    str(path),
                    path.name,
                    hash_value,
                    datetime.now(),

                    metadata.get("source_ref_consultation"),
                    metadata.get("source_org_acronyme"),
                    metadata.get("detail_url"),
                    metadata.get("dce_url"),

                    data.get("reference"),
                    objet,
                    acheteur,

                    date_text,
                    date_ts,

                    data.get("caution_provisoire_text"),
                    to_number_or_none(data.get("caution_provisoire_montant")),
                    data.get("caution_provisoire_devise"),

                    data.get("estimation_text"),
                    to_number_or_none(data.get("estimation_montant")),
                    data.get("estimation_devise"),

                    data.get("budget_text"),
                    to_number_or_none(data.get("budget_montant")),
                    data.get("budget_devise"),

                    data.get("lieu_execution"),
                    data.get("procedure_marche"),
                    data.get("categorie"),
                    data.get("delai_execution"),
                    data.get("validite_offres"),
                    data.get("visite_lieux"),

                    Jsonb(as_list(data.get("lots"))),
                    Jsonb(as_list(data.get("pieces_demandees"))),
                    Jsonb(as_list(data.get("criteres_attribution"))),
                    Jsonb(as_list(data.get("exigences_techniques"))),
                    Jsonb(as_list(data.get("mots_cles"))),
                    Jsonb(as_list(data.get("preuves"))),

                    data.get("resume"),
                    data.get("niveau_confiance"),

                    Jsonb(data),
                ),
            )

        conn.commit()


# ============================================================
# PARTIE 5 : MODÈLE IA LOCAL OLLAMA
# ============================================================

def empty_result():
    return {
        "reference": None,
        "objet": None,
        "acheteur_public": None,

        "date_limite_remise_plis_text": None,
        "date_limite_remise_plis_iso": None,

        "caution_provisoire_text": None,
        "caution_provisoire_montant": None,
        "caution_provisoire_devise": None,

        "estimation_text": None,
        "estimation_montant": None,
        "estimation_devise": None,

        "budget_text": None,
        "budget_montant": None,
        "budget_devise": None,

        "lieu_execution": None,
        "procedure_marche": None,
        "categorie": None,
        "lots": [],
        "delai_execution": None,
        "validite_offres": None,
        "visite_lieux": None,

        "pieces_demandees": [],
        "criteres_attribution": [],
        "exigences_techniques": [],
        "mots_cles": [],
        "resume": None,
        "niveau_confiance": "faible",
        "preuves": [],
    }


def make_ai_prompt(file_name, metadata, text):
    metadata_text = json.dumps(metadata, ensure_ascii=False, indent=2)

    return f"""
Extrais les informations utiles d'un document de marché public marocain.

Réponds uniquement avec un JSON valide.
Ne donne aucune explication.
Ne mets pas de markdown.
Ne commence pas par "voici".
Ne fais pas une analyse en texte.
Ne résume pas hors JSON.

Structure JSON obligatoire :

{{
  "reference": null,
  "objet": null,
  "acheteur_public": null,
  "date_limite_remise_plis_text": null,
  "date_limite_remise_plis_iso": null,
  "caution_provisoire_text": null,
  "caution_provisoire_montant": null,
  "caution_provisoire_devise": null,
  "estimation_text": null,
  "estimation_montant": null,
  "estimation_devise": null,
  "budget_text": null,
  "budget_montant": null,
  "budget_devise": null,
  "lieu_execution": null,
  "procedure_marche": null,
  "categorie": null,
  "lots": [],
  "delai_execution": null,
  "validite_offres": null,
  "visite_lieux": null,
  "pieces_demandees": [],
  "criteres_attribution": [],
  "exigences_techniques": [],
  "mots_cles": [],
  "resume": null,
  "niveau_confiance": "faible",
  "preuves": []
}}

Règles :
- Si une information est absente, mets null.
- Ne devine jamais une information absente.
- Si une information est présente dans les métadonnées scraper, tu peux l'utiliser.
- Pour les montants, donne le texte original et aussi un nombre.
- Exemple : "50 000,00 DH" devient 50000.
- Pour la devise marocaine, utilise "MAD".
- Pour date_limite_remise_plis_iso, utilise le format "YYYY-MM-DD HH:MM".
- Si l'heure manque, utilise "23:59".
- niveau_confiance doit être seulement : "faible", "moyen" ou "eleve".
- preuves doit contenir seulement de courts extraits du document.

Nom du fichier :
{file_name}

Métadonnées scraper :
{metadata_text}

Texte du document :
{text}
"""


def extract_json_from_text(text):
    if not text:
        return None

    text = text.strip()

    if text.startswith("{") and text.endswith("}"):
        return text

    start = text.find("{")
    end = text.rfind("}")

    if start == -1 or end == -1 or end <= start:
        return None

    return text[start:end + 1]


def normalize_ai_result(data):
    default = empty_result()

    if not isinstance(data, dict):
        data = {}

    for key, value in default.items():
        data.setdefault(key, value)

    for list_key in [
        "lots",
        "pieces_demandees",
        "criteres_attribution",
        "exigences_techniques",
        "mots_cles",
        "preuves",
    ]:
        data[list_key] = as_list(data.get(list_key))

    if data.get("niveau_confiance") not in ["faible", "moyen", "eleve"]:
        data["niveau_confiance"] = "faible"

    data["caution_provisoire_montant"] = to_number_or_none(data.get("caution_provisoire_montant"))
    data["estimation_montant"] = to_number_or_none(data.get("estimation_montant"))
    data["budget_montant"] = to_number_or_none(data.get("budget_montant"))

    return data


def call_ai_model(file_path, metadata, document_text):
    """
    Appelle le modèle IA local Ollama et force une réponse JSON.
    """

    path = Path(file_path)
    prompt = make_ai_prompt(path.name, metadata, document_text)

    try:
        response = ollama.chat(
            model=AI_MODEL,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Tu es un extracteur JSON strict. "
                        "Tu dois répondre uniquement avec un objet JSON valide. "
                        "Ne donne aucune explication. "
                        "Ne mets pas de markdown. "
                        "Ne commence pas par voici."
                    ),
                },
                {
                    "role": "user",
                    "content": prompt,
                },
            ],
            format="json",
            options={
                "temperature": 0,
                "num_ctx": 32768,
            },
        )

        content = response["message"]["content"]

        json_text = extract_json_from_text(content)

        if not json_text:
            print("Réponse brute du modèle local :")
            print(content[:1000])
            raise Exception("Aucun JSON valide trouvé dans la réponse du modèle local.")

        data = json.loads(json_text)
        data = normalize_ai_result(data)

        return data

    except Exception as e:
        print("Erreur appel IA locale Ollama pour :", path)
        print("Erreur :", e)

        return None


# ============================================================
# PARTIE 6 : FALLBACK REGEX SI L'IA RATE UNE INFO
# ============================================================

def is_valid_date_parts(day, month, year):
    """
    Vérifie que la date est plausible.
    Évite de prendre des numéros de décret comme 2-22-431.
    """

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


def date_text_to_iso(date_text):
    """
    Convertit une date texte en format ISO si possible.
    """

    if not date_text:
        return None

    text = clean_text(date_text)

    # Format 24/07/2026 à 11h00
    match = re.search(
        r"(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})(?:\s*(?:a|à|h|:)?\s*(\d{1,2})[:hH](\d{2}))?",
        text,
    )

    if match:
        day = int(match.group(1))
        month = int(match.group(2))
        year = int(match.group(3))

        if year < 100:
            year += 2000

        hour = int(match.group(4)) if match.group(4) else 23
        minute = int(match.group(5)) if match.group(5) else 59

        if is_valid_date_parts(day, month, year):
            return f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}"

    # Format 2026/07/24 à 11h00
    match = re.search(
        r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})(?:\s*(?:a|à|h|:)?\s*(\d{1,2})[:hH](\d{2}))?",
        text,
    )

    if match:
        year = int(match.group(1))
        month = int(match.group(2))
        day = int(match.group(3))

        hour = int(match.group(4)) if match.group(4) else 23
        minute = int(match.group(5)) if match.group(5) else 59

        if is_valid_date_parts(day, month, year):
            return f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}"

    return None


def extract_date_limite_from_text(text):
    """
    Cherche une vraie date limite dans le texte.
    Évite les faux résultats comme les numéros de décret.
    """

    if not text:
        return None

    text_clean = clean_text(text)
    text_norm = normalize_for_search(text_clean)

    keywords = [
        "date limite de remise des plis",
        "date limite",
        "remise des plis",
        "ouverture des plis",
        "seance publique",
        "séance publique",
    ]

    date_pattern_fr = r"(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})(?:\s*(?:a|à|h|:)?\s*(\d{1,2})[:hH](\d{2}))?"
    date_pattern_iso = r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})(?:\s*(?:a|à|h|:)?\s*(\d{1,2})[:hH](\d{2}))?"

    for keyword in keywords:
        keyword_norm = normalize_for_search(keyword)
        pos = text_norm.find(keyword_norm)

        if pos == -1:
            continue

        window = text_clean[max(0, pos - 300): pos + 1200]

        for match in re.finditer(date_pattern_fr, window):
            day = match.group(1)
            month = match.group(2)
            year = match.group(3)

            if is_valid_date_parts(day, month, year):
                return match.group(0)

        for match in re.finditer(date_pattern_iso, window):
            year = match.group(1)
            month = match.group(2)
            day = match.group(3)

            if is_valid_date_parts(day, month, year):
                return match.group(0)

    return None


def extract_amount_near_keyword(text, keywords):
    """
    Cherche un montant près de mots-clés.
    Gère :
    - 20.000,00 DH
    - 84 000,00 Dhs
    - DH 84 000,00
    - درهم84 000,00
    """

    if not text:
        return None, None, None

    text_clean = clean_text(text)
    text_norm = normalize_for_search(text_clean)

    currency_pattern = r"(dh|dhs|mad|dirhams?|درهم)"

    # nombre avant devise : 84 000,00 DH
    pattern_number_currency = r"(\d[\d\s.,]{1,})\s*" + currency_pattern

    # devise avant nombre : درهم84 000,00
    pattern_currency_number = currency_pattern + r"\s*(\d[\d\s.,]{1,})"

    for keyword in keywords:
        keyword_norm = normalize_for_search(keyword)
        pos = text_norm.find(keyword_norm)

        if pos == -1:
            continue

        window = text_clean[max(0, pos - 500): pos + 1500]

        match = re.search(pattern_number_currency, window, flags=re.IGNORECASE)

        if match:
            amount_text = match.group(0)
            amount_number = to_number_or_none(match.group(1))
            currency = "MAD"
            return amount_text, amount_number, currency

        match = re.search(pattern_currency_number, window, flags=re.IGNORECASE)

        if match:
            amount_text = match.group(0)
            amount_number = to_number_or_none(match.group(2))
            currency = "MAD"
            return amount_text, amount_number, currency

    return None, None, None


def apply_regex_fallbacks(data, metadata, full_text):
    """
    Complète les champs ratés par l'IA avec des règles simples.
    """

    if data is None:
        data = empty_result()

    if not data.get("objet"):
        data["objet"] = metadata.get("objet_scraper")

    if not data.get("acheteur_public"):
        data["acheteur_public"] = metadata.get("acheteur_scraper")

    if not data.get("date_limite_remise_plis_text"):
        date_text = metadata.get("date_limite_scraper") or extract_date_limite_from_text(full_text)
        data["date_limite_remise_plis_text"] = date_text

    if data.get("date_limite_remise_plis_text") and not data.get("date_limite_remise_plis_iso"):
        data["date_limite_remise_plis_iso"] = date_text_to_iso(data.get("date_limite_remise_plis_text"))

    if not data.get("caution_provisoire_montant"):
        caution_text, caution_montant, caution_devise = extract_amount_near_keyword(
            full_text,
            [
                "caution provisoire",
                "cautionnement provisoire",
                "caution personnelle et solidaire",
                "montant du cautionnement",
                "caution",
            ],
        )

        if caution_text:
            data["caution_provisoire_text"] = caution_text
            data["caution_provisoire_montant"] = caution_montant
            data["caution_provisoire_devise"] = caution_devise

    if not data.get("estimation_montant"):
        estimation_text, estimation_montant, estimation_devise = extract_amount_near_keyword(
            full_text,
            [
                "estimation",
                "estimatif",
                "montant estimatif",
                "estimation des coûts",
                "estimation des couts",
                "montant de l'estimation",
            ],
        )

        if estimation_text:
            data["estimation_text"] = estimation_text
            data["estimation_montant"] = estimation_montant
            data["estimation_devise"] = estimation_devise

    return normalize_ai_result(data)


# ============================================================
# PARTIE 7 : TRAITEMENT DES FICHIERS
# ============================================================

def get_supported_files():
    files = []

    if not FILES_DIR.exists():
        print("Dossier introuvable :", FILES_DIR)
        return files

    for file_path in FILES_DIR.rglob("*"):
        if not file_path.is_file():
            continue

        if is_noise_file(file_path):
            print("Fichier interne ignoré :", file_path)
            continue

        file_kind = detect_file_kind(file_path)

        if file_kind in ["pdf", "docx", "xlsx", "text", "zip"]:
            print("Fichier détecté :", file_path, "| type :", file_kind)
            files.append(file_path)
        else:
            print("Fichier ignoré :", file_path, "| type :", file_kind)

    return files


def process_one_file(file_path, metadata_by_file):
    path = Path(file_path)

    print()
    print("====================================")
    print("Traitement fichier :", path)
    print("====================================")

    hash_value = file_hash(path)

    if is_file_already_processed(hash_value):
        print("Fichier déjà analysé, on saute :", path.name)
        return

    metadata = find_metadata_for_file(path, metadata_by_file)

    full_text = extract_text_from_file(path)

    if not full_text.strip():
        print("Aucun texte extrait du fichier :", path.name)
        print("Possibilité : PDF scanné, image, fichier interne Office ou archive non lisible.")
        return

    if len(clean_text(full_text)) < MIN_TEXT_CHARS:
        print("Texte trop court, fichier ignoré :", path.name)
        return

    relevant_text = build_relevant_text(full_text)

    print("Texte total extrait :", len(full_text), "caractères")
    print("Texte envoyé à l'IA locale :", len(relevant_text), "caractères")

    data = call_ai_model(path, metadata, relevant_text)

    # Même si l'IA rate une partie, on complète par regex.
    data = apply_regex_fallbacks(data, metadata, full_text)

    # Si vraiment rien d'utile n'est trouvé, on n'enregistre pas.
    if (
        not data.get("objet")
        and not data.get("date_limite_remise_plis_text")
        and not data.get("caution_provisoire_montant")
        and not data.get("estimation_montant")
    ):
        print("Aucune information utile trouvée : fichier non enregistré.")
        return

    save_extraction_to_database(path, hash_value, metadata, data)

    print("Analyse enregistrée dans PostgreSQL.")
    print("Objet :", data.get("objet") or metadata.get("objet_scraper"))
    print("Date limite :", data.get("date_limite_remise_plis_text") or metadata.get("date_limite_scraper"))
    print("Caution :", data.get("caution_provisoire_text"))
    print("Caution montant :", data.get("caution_provisoire_montant"))
    print("Estimation :", data.get("estimation_text"))
    print("Estimation montant :", data.get("estimation_montant"))


def main():
    print("Traitement IA local des fichiers DCE lancé")
    print("Dossier fichiers :", FILES_DIR)
    print("Base PostgreSQL :", mask_database_url(DATABASE_URL))
    print("Modèle IA local Ollama :", AI_MODEL)

    init_database()

    metadata_by_file = load_offer_metadata_by_file()

    print("Métadonnées scraper chargées :", len(metadata_by_file))

    files = get_supported_files()

    print("Nombre de fichiers trouvés :", len(files))

    if not files:
        print("Aucun fichier à traiter.")
        return

    for file_path in files:
        process_one_file(file_path, metadata_by_file)

    print()
    print("====================================")
    print("Traitement terminé.")
    print("Les résultats sont dans PostgreSQL.")
    print("Table : documents_analyses")
    print("====================================")


if __name__ == "__main__":
    main()