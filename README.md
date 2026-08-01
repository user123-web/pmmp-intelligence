# PMMP Intelligence - Veille intelligente des marchés publics au Maroc

Ce projet est une plateforme intelligente de veille, d'analyse et de recommandation des marchés publics au Maroc à partir du portail PMMP.

## Objectif

Le système permet de :

- scraper les appels d'offres depuis le portail des marchés publics marocain ;
- télécharger les DCE ;
- extraire les informations importantes avec une IA locale via Ollama ;
- stocker les résultats dans PostgreSQL ;
- consolider plusieurs documents en une seule offre ;
- filtrer les offres par mot-clé, caution, estimation, région et date limite ;
- proposer des recommandations proches ;
- afficher une interface moderne en React ;
- ouvrir directement la vraie offre sur PMMP.

## Technologies utilisées

- Python
- Playwright
- BeautifulSoup
- Ollama
- PostgreSQL
- Flask
- React JS
- Vite
- CSS

## Architecture

```text
pmmp_scraper.py
    ↓
Téléchargement des DCE
    ↓
process_dce_ai_postgres.py
    ↓
documents_analyses
    ↓
consolidate_offres.py
    ↓
offres_consolidees
    ↓
Flask API
    ↓
React Dashboard