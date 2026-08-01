import asyncio
import json
import os
import re
import shutil
import time
import unicodedata
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse, parse_qs

from bs4 import BeautifulSoup
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError


# ============================================================
# CONFIGURATION
# ============================================================

BASE_URL = "https://www.marchespublics.gov.ma"

START_URL = (
    "https://www.marchespublics.gov.ma/index.php?"
    "AllCons=&EnCours=&page=entreprise.EntrepriseAdvancedSearch&searchAnnCons="
)

LIMIT_OFFERS = 5
MAX_OFFERS_TO_SCAN = 100

HEADLESS = os.getenv("HEADLESS", "1") == "1"

CONTACT_NAME = os.getenv("PMMP_CONTACT_NAME", "")
CONTACT_EMAIL = os.getenv("PMMP_CONTACT_EMAIL", "")

# Si UNZIP_ONLY=1 : le script dézippe seulement les anciens ZIP déjà téléchargés
UNZIP_ONLY = os.getenv("UNZIP_ONLY", "0") == "1"

DATA_DIR = Path("data_pmmp")
FILES_DIR = DATA_DIR / "files"
BROWSER_DOWNLOADS_DIR = DATA_DIR / "browser_downloads"

RESULT_FILE = DATA_DIR / "offres_5.jsonl"
HISTORY_FILE = DATA_DIR / "downloaded_offers_history.json"

DELETE_ZIP_AFTER_EXTRACT = True

# Supprime les fichiers des offres expirées
DELETE_EXPIRED_OFFERS = True


# ============================================================
# PARTIE 1 : OUTILS GÉNÉRAUX
# ============================================================

def normalize_text(text):
    text = text or ""
    text = unicodedata.normalize("NFD", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return text.lower().strip()


def clean_text(text):
    return re.sub(r"\s+", " ", text or "").strip()


def safe_name(text):
    text = clean_text(text)
    text = re.sub(r'[\\/*?:"<>|]', "_", text)
    return text[:180] or "fichier"


def get_url_param(url, param_name):
    full_url = urljoin(BASE_URL + "/index.php", url.replace("&amp;", "&"))
    parsed = urlparse(full_url)
    params = parse_qs(parsed.query)
    values = params.get(param_name)
    return values[0] if values else None


def extract_value(lines, label):
    label_norm = normalize_text(label)

    for i, line in enumerate(lines):
        line_norm = normalize_text(line)

        if line_norm.startswith(label_norm):
            if ":" in line:
                value = line.split(":", 1)[1].strip()
                if value:
                    return value

            for j in range(i + 1, min(i + 6, len(lines))):
                candidate = lines[j].strip()
                candidate_norm = normalize_text(candidate)

                if not candidate:
                    continue

                labels_to_ignore = [
                    "reference",
                    "référence",
                    "objet",
                    "acheteur public",
                    "date limite de remise des plis",
                    "procedure",
                    "procédure",
                    "categorie",
                    "catégorie",
                    "lieu d'execution",
                    "lieu d’execution",
                    "lieu d'exécution",
                    "documents",
                    "pieces jointes",
                    "pièces jointes",
                ]

                if candidate_norm in labels_to_ignore:
                    continue

                return candidate

    return None


# ============================================================
# PARTIE 2 : HISTORIQUE POUR ÉVITER LES DOUBLONS
# ============================================================

def offer_key(offer):
    return f"{offer.get('ref', '')}__{offer.get('org', '')}"


def load_download_history():
    history = {}

    if HISTORY_FILE.exists():
        try:
            history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except Exception:
            history = {}

    # On importe aussi le dernier fichier résultat s'il existe
    if RESULT_FILE.exists():
        try:
            for line in RESULT_FILE.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue

                item = json.loads(line)

                ref = item.get("ref_consultation")
                org = item.get("org_acronyme")
                files = item.get("files", [])

                if not ref or not org or not files:
                    continue

                existing_files = [file for file in files if Path(file).exists()]

                if not existing_files:
                    continue

                key = f"{ref}__{org}"

                history[key] = {
                    "ref": ref,
                    "org": org,
                    "objet": item.get("objet"),
                    "date_limite": item.get("date_limite"),
                    "acheteur": item.get("acheteur"),
                    "detail_url": item.get("detail_url"),
                    "dce_url": item.get("dce_url"),
                    "files": existing_files,
                    "source": "offres_5.jsonl",
                }

        except Exception:
            pass

    return history


def save_download_history(history):
    DATA_DIR.mkdir(exist_ok=True)

    HISTORY_FILE.write_text(
        json.dumps(history, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def already_downloaded(offer, history):
    key = offer_key(offer)

    if key not in history:
        return False

    files = history[key].get("files", [])

    for file in files:
        if Path(file).exists():
            return True

    return False


def add_to_history(offer, item, history):
    key = offer_key(offer)

    history[key] = {
        "ref": offer.get("ref"),
        "org": offer.get("org"),
        "objet": item.get("objet"),
        "date_limite": item.get("date_limite"),
        "acheteur": item.get("acheteur"),
        "detail_url": item.get("detail_url"),
        "dce_url": item.get("dce_url"),
        "files": item.get("files", []),
        "downloaded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }

    save_download_history(history)


# ============================================================
# PARTIE 3 : SUPPRESSION DES OFFRES EXPIRÉES
# ============================================================

def parse_pmmp_date(date_text):
    if not date_text:
        return None

    date_text = clean_text(date_text)

    match = re.search(
        r"(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})(?:\D+(\d{1,2})[:hH](\d{2}))?",
        date_text,
    )

    if not match:
        return None

    day = int(match.group(1))
    month = int(match.group(2))
    year = int(match.group(3))

    if year < 100:
        year += 2000

    hour = int(match.group(4)) if match.group(4) else 23
    minute = int(match.group(5)) if match.group(5) else 59

    try:
        return datetime(year, month, day, hour, minute)
    except ValueError:
        return None


def is_offer_expired(date_limite):
    deadline = parse_pmmp_date(date_limite)

    if not deadline:
        return False

    return deadline < datetime.now()


def is_inside_files_dir(path):
    try:
        Path(path).resolve().relative_to(FILES_DIR.resolve())
        return True
    except Exception:
        return False


def get_offer_folder_from_file(file_path):
    try:
        path = Path(file_path).resolve()
        files_root = FILES_DIR.resolve()
        relative_path = path.relative_to(files_root)

        if not relative_path.parts:
            return None

        offer_folder = files_root / relative_path.parts[0]

        if offer_folder == files_root:
            return None

        return offer_folder

    except Exception:
        return None


def delete_file_safely(file_path):
    path = Path(file_path)

    if not path.exists():
        return

    if not is_inside_files_dir(path):
        print("Suppression refusée hors dossier files :", path)
        return

    try:
        if path.is_file():
            path.unlink()
            print("Fichier expiré supprimé :", path)
    except Exception as e:
        print("Erreur suppression fichier :", path)
        print("Erreur :", e)


def delete_offer_folder_safely(folder_path):
    folder = Path(folder_path)

    if not folder.exists():
        return

    if not is_inside_files_dir(folder):
        print("Suppression refusée hors dossier files :", folder)
        return

    if folder.resolve() == FILES_DIR.resolve():
        print("Suppression refusée du dossier principal files.")
        return

    try:
        if folder.is_dir():
            shutil.rmtree(folder)
            print("Dossier d'offre expirée supprimé :", folder)
        elif folder.is_file():
            folder.unlink()
            print("Fichier expiré supprimé :", folder)

    except Exception as e:
        print("Erreur suppression dossier :", folder)
        print("Erreur :", e)


def remove_expired_from_result_file(expired_keys):
    if not RESULT_FILE.exists():
        return

    new_lines = []

    for line in RESULT_FILE.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue

        try:
            item = json.loads(line)
        except Exception:
            new_lines.append(line)
            continue

        ref = item.get("ref_consultation")
        org = item.get("org_acronyme")
        key = f"{ref}__{org}"

        if key in expired_keys:
            print("Offre expirée retirée de offres_5.jsonl :", key)
            continue

        new_lines.append(json.dumps(item, ensure_ascii=False))

    RESULT_FILE.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def cleanup_expired_offers(history):
    if not history:
        return history

    expired_keys = []

    for key, item in list(history.items()):
        date_limite = item.get("date_limite")

        if not is_offer_expired(date_limite):
            continue

        print()
        print("Offre expirée détectée :", key)
        print("Date limite :", date_limite)

        folders_to_delete = set()
        files_to_delete = []

        for file in item.get("files", []):
            offer_folder = get_offer_folder_from_file(file)

            if offer_folder:
                folders_to_delete.add(str(offer_folder))
            else:
                files_to_delete.append(file)

        for folder in folders_to_delete:
            delete_offer_folder_safely(folder)

        for file in files_to_delete:
            delete_file_safely(file)

        expired_keys.append(key)
        del history[key]

    if expired_keys:
        save_download_history(history)
        remove_expired_from_result_file(expired_keys)

        print()
        print("Nettoyage des offres expirées terminé.")
        print("Offres expirées supprimées :", len(expired_keys))
    else:
        print("Aucune offre expirée à supprimer.")

    return history


# ============================================================
# PARTIE 4 : DÉZIPPAGE AUTOMATIQUE
# ============================================================

def is_zip_file(file_path):
    path = Path(file_path)

    if not path.exists() or not path.is_file():
        return False

    try:
        return zipfile.is_zipfile(path)
    except Exception:
        return False


def get_extract_folder(zip_path):
    zip_path = Path(zip_path)

    if zip_path.suffix:
        return zip_path.with_suffix("")

    return zip_path.parent / f"{zip_path.name}_extracted"


def unique_target_path(folder, file_name):
    target = folder / safe_name(file_name)

    if not target.exists():
        return target

    stem = target.stem
    suffix = target.suffix

    for i in range(2, 1000):
        candidate = folder / f"{stem}_{i}{suffix}"

        if not candidate.exists():
            return candidate

    return folder / f"{stem}_{int(time.time())}{suffix}"


def unzip_file(zip_path):
    zip_path = Path(zip_path)
    extract_folder = get_extract_folder(zip_path)
    extract_folder.mkdir(parents=True, exist_ok=True)

    extracted_files = []

    print()
    print("ZIP trouvé :", zip_path)
    print("Extraction vers :", extract_folder)

    try:
        with zipfile.ZipFile(zip_path, "r") as zip_ref:
            for member in zip_ref.infolist():
                if member.is_dir():
                    continue

                original_name = Path(member.filename).name

                if not original_name:
                    continue

                target_path = unique_target_path(extract_folder, original_name)

                with zip_ref.open(member) as source, open(target_path, "wb") as target:
                    shutil.copyfileobj(source, target)

                print("Fichier extrait :", target_path)
                extracted_files.append(str(target_path))

        if DELETE_ZIP_AFTER_EXTRACT:
            zip_path.unlink()
            print("ZIP supprimé :", zip_path)

        return extracted_files

    except Exception as e:
        print("Erreur extraction ZIP :", zip_path)
        print("Erreur :", e)
        return []


def update_jsonl_file(zip_to_extracted):
    if not RESULT_FILE.exists():
        return

    backup = RESULT_FILE.with_suffix(".jsonl.backup_before_unzip")

    if not backup.exists():
        shutil.copy2(RESULT_FILE, backup)

    new_lines = []

    for line in RESULT_FILE.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue

        try:
            item = json.loads(line)
        except Exception:
            new_lines.append(line)
            continue

        new_files = []

        for file in item.get("files", []):
            file_path = Path(file)
            matched = False

            for zip_path, extracted_files in zip_to_extracted.items():
                try:
                    same_file = (
                        str(file_path) == str(zip_path)
                        or str(file_path.resolve()) == str(zip_path.resolve())
                    )
                except Exception:
                    same_file = str(file_path) == str(zip_path)

                if same_file:
                    new_files.extend(extracted_files)
                    matched = True
                    break

            if not matched:
                new_files.append(file)

        item["files"] = new_files
        new_lines.append(json.dumps(item, ensure_ascii=False))

    RESULT_FILE.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    print("Fichier résultat mis à jour :", RESULT_FILE)


def update_history_file(zip_to_extracted):
    if not HISTORY_FILE.exists():
        return

    backup = HISTORY_FILE.with_suffix(".json.backup_before_unzip")

    if not backup.exists():
        shutil.copy2(HISTORY_FILE, backup)

    try:
        history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except Exception:
        print("Impossible de lire l'historique :", HISTORY_FILE)
        return

    for key, item in history.items():
        new_files = []

        for file in item.get("files", []):
            file_path = Path(file)
            matched = False

            for zip_path, extracted_files in zip_to_extracted.items():
                try:
                    same_file = (
                        str(file_path) == str(zip_path)
                        or str(file_path.resolve()) == str(zip_path.resolve())
                    )
                except Exception:
                    same_file = str(file_path) == str(zip_path)

                if same_file:
                    new_files.extend(extracted_files)
                    matched = True
                    break

            if not matched:
                new_files.append(file)

        item["files"] = new_files

    HISTORY_FILE.write_text(
        json.dumps(history, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("Historique mis à jour :", HISTORY_FILE)


def process_existing_zip_files():
    if not FILES_DIR.exists():
        print("Dossier fichiers introuvable :", FILES_DIR)
        return

    zip_files = []

    for file_path in FILES_DIR.rglob("*"):
        if not file_path.is_file():
            continue

        if file_path.name.lower() == "debug_page.html":
            continue

        if is_zip_file(file_path):
            zip_files.append(file_path)

    if not zip_files:
        print("Aucun ancien ZIP à dézipper.")
        return

    print()
    print("Dézippage des anciens ZIP déjà téléchargés...")
    print("Nombre de ZIP trouvés :", len(zip_files))

    zip_to_extracted = {}

    for zip_path in zip_files:
        extracted_files = unzip_file(zip_path)

        if extracted_files:
            zip_to_extracted[zip_path] = extracted_files

    if zip_to_extracted:
        update_jsonl_file(zip_to_extracted)
        update_history_file(zip_to_extracted)

    print()
    print("Dézippage terminé.")
    print("ZIP traités :", len(zip_to_extracted))


# ============================================================
# PARTIE 5 : SCRAPER PMMP
# ============================================================

async def get_stable_html(page):
    for attempt in range(10):
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=30000)
            await page.wait_for_timeout(2500)
            return await page.content()

        except Exception:
            print("Page encore en chargement, tentative", attempt + 1)
            await page.wait_for_timeout(3000)

    raise Exception("Impossible de lire la page PMMP.")


async def fill_contact_form(page):
    await page.evaluate(
        """
        ({name, email}) => {
            const normalize = s => (s || "")
                .normalize("NFD")
                .replace(/[\\u0300-\\u036f]/g, "")
                .toLowerCase();

            const visible = el => {
                const style = window.getComputedStyle(el);
                const rect = el.getBoundingClientRect();

                return style &&
                    style.display !== "none" &&
                    style.visibility !== "hidden" &&
                    rect.width > 0 &&
                    rect.height > 0 &&
                    !el.disabled &&
                    !el.readOnly;
            };

            const setValue = (el, value) => {
                el.focus();
                el.value = value;
                el.dispatchEvent(new Event("input", {bubbles: true}));
                el.dispatchEvent(new Event("change", {bubbles: true}));
                el.blur();
            };

            const fields = Array.from(document.querySelectorAll("input, textarea, select"))
                .filter(visible);

            for (const field of fields) {
                const info = normalize([
                    field.name || "",
                    field.id || "",
                    field.placeholder || "",
                    field.type || "",
                    field.title || "",
                    field.getAttribute("aria-label") || "",
                    field.parentElement ? field.parentElement.innerText : ""
                ].join(" "));

                const type = normalize(field.getAttribute("type"));

                if (
                    email &&
                    (
                        type === "email" ||
                        info.includes("mail") ||
                        info.includes("email") ||
                        info.includes("courriel")
                    )
                ) {
                    setValue(field, email);
                    continue;
                }

                if (
                    name &&
                    (
                        info.includes("nom") ||
                        info.includes("contact") ||
                        info.includes("raison") ||
                        info.includes("societe") ||
                        info.includes("société") ||
                        info.includes("entreprise")
                    )
                ) {
                    setValue(field, name);
                    continue;
                }

                if (field.tagName.toLowerCase() === "select") {
                    if (field.options.length > 1) {
                        field.selectedIndex = 1;
                        field.dispatchEvent(new Event("change", {bubbles: true}));
                    }
                }
            }

            const checkboxes = Array.from(document.querySelectorAll("input[type='checkbox']"))
                .filter(el => !el.disabled);

            for (const checkbox of checkboxes) {
                if (!checkbox.checked) {
                    checkbox.click();
                }
            }
        }
        """,
        {
            "name": CONTACT_NAME,
            "email": CONTACT_EMAIL,
        },
    )


async def click_download_button(page):
    return await page.evaluate(
        """
        () => {
            const normalize = s => (s || "")
                .normalize("NFD")
                .replace(/[\\u0300-\\u036f]/g, "")
                .toLowerCase()
                .trim();

            const visible = el => {
                const style = window.getComputedStyle(el);
                const rect = el.getBoundingClientRect();

                return style &&
                    style.display !== "none" &&
                    style.visibility !== "hidden" &&
                    rect.width > 0 &&
                    rect.height > 0 &&
                    !el.disabled;
            };

            const keywords = [
                "telecharger",
                "télécharger",
                "nouveau telechargement",
                "nouveau téléchargement",
                "valider",
                "confirmer",
                "continuer",
                "enregistrer"
            ];

            const badKeywords = [
                "retour",
                "annuler",
                "question",
                "depot",
                "dépôt",
                "echange",
                "échange"
            ];

            const elements = Array.from(
                document.querySelectorAll("a, button, input[type='button'], input[type='submit']")
            ).filter(visible);

            for (const el of elements) {
                const text = normalize([
                    el.innerText || "",
                    el.value || "",
                    el.title || "",
                    el.getAttribute("aria-label") || "",
                    el.getAttribute("href") || ""
                ].join(" "));

                if (!text) {
                    continue;
                }

                if (badKeywords.some(k => text.includes(k))) {
                    continue;
                }

                if (keywords.some(k => text.includes(k))) {
                    el.scrollIntoView({block: "center"});
                    el.click();
                    return text;
                }
            }

            return null;
        }
        """
    )


async def get_many_real_offers(page):
    await page.goto(START_URL, wait_until="domcontentloaded", timeout=120000)
    await page.wait_for_timeout(8000)

    html = await get_stable_html(page)
    soup = BeautifulSoup(html, "lxml")

    offers = []
    seen_refs = set()

    for a in soup.select("a[href]"):
        href = a.get("href", "")
        href = href.replace("&amp;", "&")

        if "refConsultation=" not in href or "orgAcronyme=" not in href:
            continue

        ref = get_url_param(href, "refConsultation")
        org = get_url_param(href, "orgAcronyme")

        if not ref or not org:
            continue

        key = (ref, org)

        if key in seen_refs:
            continue

        seen_refs.add(key)

        detail_url = (
            BASE_URL
            + "/index.php?page=entreprise.EntrepriseDetailConsultation"
            + f"&refConsultation={ref}"
            + f"&orgAcronyme={org}"
        )

        dce_url = (
            BASE_URL
            + "/index.php?page=entreprise.EntrepriseDemandeTelechargementDce"
            + f"&refConsultation={ref}"
            + f"&orgAcronyme={org}"
        )

        offers.append(
            {
                "ref": ref,
                "org": org,
                "detail_url": detail_url,
                "dce_url": dce_url,
            }
        )

        if len(offers) >= MAX_OFFERS_TO_SCAN:
            break

    return offers


async def extract_offer_info(page):
    html = await get_stable_html(page)
    soup = BeautifulSoup(html, "lxml")

    text = soup.get_text("\n")
    lines = [clean_text(line) for line in text.split("\n") if clean_text(line)]

    info = {
        "reference": extract_value(lines, "reference"),
        "objet": extract_value(lines, "objet"),
        "acheteur": extract_value(lines, "acheteur public"),
        "date_limite": extract_value(lines, "date limite de remise des plis"),
        "raw_text": "\n".join(lines)[:20000],
        "html": html,
    }

    return info


async def auto_download_dce(page, offer, folder):
    await page.goto(offer["dce_url"], wait_until="domcontentloaded", timeout=120000)
    await page.wait_for_timeout(4000)

    folder.mkdir(parents=True, exist_ok=True)

    for attempt in range(8):
        await fill_contact_form(page)
        await page.wait_for_timeout(1000)

        print("Tentative téléchargement automatique :", attempt + 1)

        try:
            async with page.expect_download(timeout=25000) as download_info:
                clicked_text = await click_download_button(page)

                if not clicked_text:
                    raise Exception("Aucun bouton de téléchargement trouvé.")

            download = await download_info.value

            suggested_name = download.suggested_filename or f"dce_{int(time.time())}"
            destination = folder / safe_name(suggested_name)

            if destination.exists():
                print("Fichier déjà présent, pas de duplication :", destination)

                if is_zip_file(destination):
                    extracted_files = unzip_file(destination)

                    return {
                        "detected_file": suggested_name,
                        "copied_file": str(get_extract_folder(destination)),
                        "files": extracted_files,
                        "is_zip_extracted": True,
                    }

                return {
                    "detected_file": suggested_name,
                    "copied_file": str(destination),
                    "files": [str(destination)],
                    "is_zip_extracted": False,
                }

            await download.save_as(str(destination))

            if is_zip_file(destination):
                extracted_files = unzip_file(destination)

                return {
                    "detected_file": suggested_name,
                    "copied_file": str(get_extract_folder(destination)),
                    "files": extracted_files,
                    "is_zip_extracted": True,
                }

            return {
                "detected_file": suggested_name,
                "copied_file": str(destination),
                "files": [str(destination)],
                "is_zip_extracted": False,
            }

        except PlaywrightTimeoutError:
            print("Aucun fichier reçu après le clic. On réessaie.")

            try:
                await page.wait_for_load_state("domcontentloaded", timeout=30000)
            except Exception:
                pass

            await page.wait_for_timeout(3000)

        except Exception as e:
            print("Téléchargement auto non déclenché :", e)
            await page.wait_for_timeout(3000)

    raise Exception("Impossible de télécharger automatiquement le DCE.")


async def scrape_one_offer(context, offer, index):
    page = await context.new_page()

    result = {
        "index": index,
        "ref_consultation": offer["ref"],
        "org_acronyme": offer["org"],
        "detail_url": offer["detail_url"],
        "dce_url": offer["dce_url"],
        "reference": None,
        "objet": None,
        "acheteur": None,
        "date_limite": None,
        "files": [],
        "error": None,
    }

    try:
        await page.goto(offer["detail_url"], wait_until="domcontentloaded", timeout=120000)
        await page.wait_for_timeout(3000)

        info = await extract_offer_info(page)

        result["reference"] = info["reference"]
        result["objet"] = info["objet"]
        result["acheteur"] = info["acheteur"]
        result["date_limite"] = info["date_limite"]
        result["raw_text"] = info["raw_text"]

        folder_name = safe_name(result["reference"] or f"offre_{index}")
        folder = FILES_DIR / f"{index}_{folder_name}"
        folder.mkdir(parents=True, exist_ok=True)

        debug_file = folder / "debug_page.html"
        debug_file.write_text(info["html"], encoding="utf-8")

        print()
        print("====================================")
        print(f"OFFRE {index}/{LIMIT_OFFERS}")
        print("Objet :", result["objet"])
        print("Date limite :", result["date_limite"])
        print("Acheteur public :", result["acheteur"])
        print("====================================")

        downloaded = await auto_download_dce(page, offer, folder)

        result["files"] = downloaded.get("files", [])

        print("Fichier détecté :", downloaded["detected_file"])

        if downloaded.get("is_zip_extracted"):
            print("ZIP extrait dans :", downloaded["copied_file"])
        else:
            print("Fichier copié dans :", downloaded["copied_file"])

        print("Objet :", result["objet"])
        print("Date limite :", result["date_limite"])
        print("Acheteur public :", result["acheteur"])
        print("Fichiers téléchargés :", len(result["files"]))
        print(f"Offre {index} terminée.")

    except Exception as e:
        result["error"] = str(e)
        print("Erreur sur offre", index, ":", e)

    finally:
        await page.close()

    return result


# ============================================================
# PARTIE 6 : MAIN
# ============================================================

async def main():
    DATA_DIR.mkdir(exist_ok=True)
    FILES_DIR.mkdir(exist_ok=True)
    BROWSER_DOWNLOADS_DIR.mkdir(exist_ok=True)

    print("Scraper PMMP lancé")
    print("Headless :", HEADLESS)
    print("Mode dézippage uniquement :", UNZIP_ONLY)
    print("Suppression ZIP après extraction :", DELETE_ZIP_AFTER_EXTRACT)
    print("Suppression des offres expirées :", DELETE_EXPIRED_OFFERS)
    print("Nombre de nouveaux DCE à télécharger :", LIMIT_OFFERS)
    print("Nom utilisé :", CONTACT_NAME)
    print("Email utilisé :", CONTACT_EMAIL)

    # 1. Toujours commencer par dézipper les anciens ZIP existants
    process_existing_zip_files()

    if UNZIP_ONLY:
        print()
        print("Mode UNZIP_ONLY activé : aucun téléchargement lancé.")
        print("Terminé.")
        return

    # 2. Charger l'historique après le dézippage
    history = load_download_history()
    print("Offres déjà téléchargées dans l'historique :", len(history))

    if DELETE_EXPIRED_OFFERS:
        history = cleanup_expired_offers(history)
        print("Offres restantes après nettoyage :", len(history))

    downloaded_results = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=HEADLESS,
            downloads_path=str(BROWSER_DOWNLOADS_DIR),
        )

        context = await browser.new_context(
            accept_downloads=True,
            locale="fr-FR",
        )

        page = await context.new_page()

        offers = await get_many_real_offers(page)

        print("Offres trouvées :", len(offers))

        await page.close()

        if len(offers) == 0:
            print("Aucune offre trouvée.")
            await browser.close()
            return

        # Le fichier offres_5.jsonl contient seulement le dernier run
        with RESULT_FILE.open("w", encoding="utf-8") as f:
            for offer_index, offer in enumerate(offers, start=1):
                if len(downloaded_results) >= LIMIT_OFFERS:
                    break

                if already_downloaded(offer, history):
                    print("Offre déjà téléchargée, on saute :", offer.get("ref"))
                    continue

                display_index = len(downloaded_results) + 1

                print()
                print("====================================")
                print(f"Téléchargement DCE {display_index}/{LIMIT_OFFERS}")
                print("Offre source :", offer_index)
                print("Référence PMMP :", offer.get("ref"))
                print("DCE :", offer["dce_url"])
                print("====================================")

                item = await scrape_one_offer(context, offer, display_index)

                if item.get("files"):
                    downloaded_results.append(item)

                    add_to_history(offer, item, history)

                    f.write(json.dumps(item, ensure_ascii=False) + "\n")
                    f.flush()

                    print()
                    print(f"Téléchargements réussis : {len(downloaded_results)}/{LIMIT_OFFERS}")
                    print()

                else:
                    print()
                    print("Cette offre n'a pas été téléchargée.")
                    print("Le script passe à une autre offre.")
                    print()

        await browser.close()

    print()
    print("====================================")
    print("RÉSUMÉ DES OFFRES TÉLÉCHARGÉES")
    print("====================================")

    for item in downloaded_results:
        print()
        print(f"Offre {item['index']}")
        print("Objet :", item.get("objet"))
        print("Date limite :", item.get("date_limite"))
        print("Acheteur public :", item.get("acheteur"))
        print("Fichiers téléchargés :", len(item.get("files", [])))

        for file in item.get("files", []):
            print("Fichier :", file)

    print()
    print("Total nouveaux téléchargements :", len(downloaded_results), "/", LIMIT_OFFERS)
    print("Résultat du dernier run :", RESULT_FILE)
    print("Historique :", HISTORY_FILE)
    print("Fichiers :", FILES_DIR)

    if len(downloaded_results) == LIMIT_OFFERS:
        print("Les 5 nouvelles offres sont téléchargées et dézippées.")
    else:
        print("Moins de 5 nouvelles offres ont été téléchargées.")
        print("Les offres déjà téléchargées n'ont pas été dupliquées.")


if __name__ == "__main__":
    asyncio.run(main())