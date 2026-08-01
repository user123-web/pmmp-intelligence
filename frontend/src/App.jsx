import { useEffect, useMemo, useState } from "react";
import "./App.css";

const API_BASE_URL = "http://127.0.0.1:5000";

function formatAmount(value) {
  if (value === null || value === undefined || value === "") {
    return "Non trouvé";
  }

  const number = Number(value);

  if (Number.isNaN(number)) {
    return String(value);
  }

  return `${number.toLocaleString("fr-FR")} MAD`;
}

function safeText(value) {
  if (value === null || value === undefined || String(value).trim() === "") {
    return "Non trouvé";
  }

  return String(value);
}

function buildQueryParams(filters) {
  const params = new URLSearchParams();

  if (filters.keyword?.trim()) {
    params.append("keyword", filters.keyword.trim());
  }

  if (filters.region?.trim()) {
    params.append("region", filters.region.trim());
  }

  if (filters.dateFrom) {
    params.append("date_from", filters.dateFrom);
  }

  if (filters.dateTo) {
    params.append("date_to", filters.dateTo);
  }

  if (filters.maxCaution?.trim()) {
    params.append("max_caution", filters.maxCaution.trim());
  }

  if (filters.maxEstimation?.trim()) {
    params.append("max_estimation", filters.maxEstimation.trim());
  }

  params.append("category", filters.category || "Toutes");
  params.append("procedure", filters.procedure || "Toutes");
  params.append("confidence", filters.confidence || "Tous");
  params.append("future_only", filters.futureOnly ? "true" : "false");
  params.append("limit", String(filters.limit || 20));

  return params;
}

function StatCard({ label, value, icon, accent }) {
  return (
    <div className={`stat-card ${accent || ""}`}>
      <div className="stat-icon">{icon}</div>
      <div>
        <p>{label}</p>
        <strong>{value}</strong>
      </div>
    </div>
  );
}

function OfferCard({ offer, title, recommendation, compact = false }) {
  return (
    <article className={`offer-card ${compact ? "compact" : ""}`}>
      <div className="offer-top">
        <div>
          <p className="offer-type">{title}</p>
          <h3>{safeText(offer.objet)}</h3>
        </div>

        <span className={`confidence-badge ${offer.niveau_confiance || "unknown"}`}>
          {safeText(offer.niveau_confiance)}
        </span>
      </div>

      {recommendation && (
        <div className="reason-box">
          <strong>Pourquoi ce marché est proposé ?</strong>
          <ul>
            {recommendation.reasons?.map((reason, index) => (
              <li key={index}>{reason}</li>
            ))}
          </ul>
          <span>Score recommandation : {recommendation.score}</span>
        </div>
      )}

      <div className="offer-info-grid">
        <div>
          <p><span>Référence</span>{safeText(offer.source_ref_consultation)}</p>
          <p><span>Organisme</span>{safeText(offer.source_org_acronyme)}</p>
          <p><span>Acheteur</span>{safeText(offer.acheteur_public)}</p>
          <p><span>Procédure</span>{safeText(offer.procedure_marche)}</p>
        </div>

        <div>
          <p><span>Date limite</span>{safeText(offer.date_limite_remise_plis_text)}</p>
          <p><span>Lieu / région détecté</span>{safeText(offer.lieu_execution)}</p>
          <p><span>Caution</span>{formatAmount(offer.caution_provisoire_montant)}</p>
          <p><span>Estimation</span>{formatAmount(offer.estimation_montant)}</p>
          <p><span>Documents</span>{safeText(offer.document_count)}</p>
        </div>
      </div>

      {!compact && offer.resume && (
        <div className="resume-box">
          <strong>Résumé</strong>
          <p>{offer.resume}</p>
        </div>
      )}

      <div className="offer-actions">
        {offer.detail_url_full ? (
          <a
            href={offer.detail_url_full}
            target="_blank"
            rel="noreferrer"
            className="button primary"
          >
            Ouvrir l’offre PMMP
          </a>
        ) : (
          <button className="button disabled" disabled>
            Lien offre non trouvé
          </button>
        )}

        {offer.dce_url_full ? (
          <a
            href={offer.dce_url_full}
            target="_blank"
            rel="noreferrer"
            className="button secondary"
          >
            Ouvrir / télécharger DCE
          </a>
        ) : (
          <button className="button disabled" disabled>
            Lien DCE non trouvé
          </button>
        )}
      </div>
    </article>
  );
}

function NotificationCard({ item, onSeen }) {
  const offer = item.offer;

  return (
    <div className="notification-card">
      <div className="notification-header">
        <span>Nouvelle offre intéressante</span>
        <strong>{item.score}</strong>
      </div>

      <h4>{safeText(offer.objet)}</h4>

      <p className="notification-meta">
        Caution : {formatAmount(offer.caution_provisoire_montant)}
      </p>

      <p className="notification-meta">
        Région : {safeText(offer.lieu_execution)}
      </p>

      <ul>
        {item.reasons?.slice(0, 3).map((reason, index) => (
          <li key={index}>{reason}</li>
        ))}
      </ul>

      <div className="notification-actions">
        {offer.detail_url_full && (
          <a href={offer.detail_url_full} target="_blank" rel="noreferrer">
            Voir PMMP
          </a>
        )}

        <button onClick={() => onSeen(offer.offer_key)}>
          Marquer comme vue
        </button>
      </div>
    </div>
  );
}

function App() {
  const [apiStatus, setApiStatus] = useState(null);
  const [dashboard, setDashboard] = useState(null);
  const [options, setOptions] = useState({
    categories: [],
    procedures: [],
    confidences: [],
  });

  const [preferences, setPreferences] = useState({
    keywords: "",
    region: "",
    max_caution: "",
    max_estimation: "",
    category: "Toutes",
    procedure_marche: "Toutes",
    confidence: "Tous",
  });

  const [filters, setFilters] = useState({
    keyword: "",
    region: "",
    dateFrom: "",
    dateTo: "",
    maxCaution: "",
    maxEstimation: "",
    category: "Toutes",
    procedure: "Toutes",
    confidence: "Tous",
    futureOnly: false,
    limit: 20,
  });

  const [directResults, setDirectResults] = useState([]);
  const [recommendations, setRecommendations] = useState([]);
  const [notifications, setNotifications] = useState([]);

  const [loading, setLoading] = useState(false);
  const [savingPreferences, setSavingPreferences] = useState(false);
  const [error, setError] = useState("");

  const backendIsOk = apiStatus?.status === "ok";

  const activeFiltersText = useMemo(() => {
    const parts = [];

    if (filters.keyword) parts.push(`mot-clé : ${filters.keyword}`);
    if (filters.region) parts.push(`région : ${filters.region}`);
    if (filters.dateFrom) parts.push(`date limite après : ${filters.dateFrom}`);
    if (filters.dateTo) parts.push(`date limite avant : ${filters.dateTo}`);
    if (filters.maxCaution) parts.push(`caution ≤ ${filters.maxCaution} MAD`);
    if (filters.maxEstimation) parts.push(`estimation ≤ ${filters.maxEstimation} MAD`);
    if (filters.category !== "Toutes") parts.push(`catégorie : ${filters.category}`);
    if (filters.procedure !== "Toutes") parts.push(`procédure : ${filters.procedure}`);
    if (filters.confidence !== "Tous") parts.push(`confiance : ${filters.confidence}`);
    if (filters.futureOnly) parts.push("offres non expirées");

    return parts.length ? parts.join(" · ") : "Aucun filtre strict choisi";
  }, [filters]);

  async function loadHealth() {
    try {
      const response = await fetch(`${API_BASE_URL}/api/health`);
      const data = await response.json();
      setApiStatus(data);
    } catch {
      setApiStatus({
        status: "error",
        message: "Backend Flask non accessible",
      });
    }
  }

  async function loadDashboard() {
    try {
      const response = await fetch(`${API_BASE_URL}/api/dashboard`);
      const data = await response.json();

      if (!response.ok) {
        throw new Error(data.message || "Erreur dashboard");
      }

      setDashboard(data);
    } catch (err) {
      setError(err.message);
    }
  }

  async function loadOptions() {
    try {
      const response = await fetch(`${API_BASE_URL}/api/options`);
      const data = await response.json();

      if (!response.ok) {
        throw new Error(data.message || "Erreur options");
      }

      setOptions({
        categories: data.categories || [],
        procedures: data.procedures || [],
        confidences: data.confidences || [],
      });
    } catch (err) {
      setError(err.message);
    }
  }

  async function loadPreferences() {
    try {
      const response = await fetch(`${API_BASE_URL}/api/preferences`);
      const data = await response.json();

      if (!response.ok) {
        throw new Error(data.message || "Erreur préférences");
      }

      const pref = data.preferences || {};

      setPreferences({
        keywords: pref.keywords || "",
        region: pref.region || "",
        max_caution: pref.max_caution || "",
        max_estimation: pref.max_estimation || "",
        category: pref.category || "Toutes",
        procedure_marche: pref.procedure_marche || "Toutes",
        confidence: pref.confidence || "Tous",
      });
    } catch (err) {
      setError(err.message);
    }
  }

  async function savePreferences() {
    setSavingPreferences(true);
    setError("");

    try {
      const response = await fetch(`${API_BASE_URL}/api/preferences`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify(preferences),
      });

      const data = await response.json();

      if (!response.ok) {
        throw new Error(data.message || "Erreur sauvegarde préférences");
      }

      await loadPreferences();
      await loadNotifications();
      await loadDashboard();
    } catch (err) {
      setError(err.message);
    } finally {
      setSavingPreferences(false);
    }
  }

  async function loadNotifications() {
    try {
      const response = await fetch(`${API_BASE_URL}/api/notifications?limit=10`);
      const data = await response.json();

      if (!response.ok) {
        throw new Error(data.message || "Erreur notifications");
      }

      setNotifications(data.notifications || []);
    } catch (err) {
      setError(err.message);
    }
  }

  async function searchOffers() {
    setLoading(true);
    setError("");

    try {
      const params = buildQueryParams(filters);
      const response = await fetch(`${API_BASE_URL}/api/offres?${params.toString()}`);
      const data = await response.json();

      if (!response.ok) {
        throw new Error(data.message || "Erreur recherche offres");
      }

      setDirectResults(data.direct_results || []);
      setRecommendations(data.recommendations || []);
      await loadDashboard();
      await loadNotifications();
    } catch (err) {
      setError(err.message);
      setDirectResults([]);
      setRecommendations([]);
    } finally {
      setLoading(false);
    }
  }

  async function markSeen(offerKey) {
    try {
      const response = await fetch(`${API_BASE_URL}/api/mark-seen`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ offer_key: offerKey }),
      });

      const data = await response.json();

      if (!response.ok) {
        throw new Error(data.message || "Erreur mark-seen");
      }

      await loadNotifications();
      await loadDashboard();
    } catch (err) {
      setError(err.message);
    }
  }

  function applyPreferencesToSearch() {
    setFilters({
      keyword: preferences.keywords || "",
      region: preferences.region || "",
      dateFrom: "",
      dateTo: "",
      maxCaution: preferences.max_caution ? String(preferences.max_caution) : "",
      maxEstimation: preferences.max_estimation ? String(preferences.max_estimation) : "",
      category: preferences.category || "Toutes",
      procedure: preferences.procedure_marche || "Toutes",
      confidence: preferences.confidence || "Tous",
      futureOnly: true,
      limit: 20,
    });
  }

  useEffect(() => {
    loadHealth();
    loadOptions();
    loadPreferences();
    loadDashboard();
    loadNotifications();
    searchOffers();
  }, []);

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-logo">PM</div>
          <div>
            <h2>PMMP Intelligence</h2>
            <p>Veille des marchés publics</p>
          </div>
        </div>

        <div className={`backend-status ${backendIsOk ? "online" : "offline"}`}>
          <span></span>
          <div>
            <strong>Backend Flask</strong>
            <p>
              {backendIsOk
                ? `${apiStatus.offres_count} offres connectées`
                : apiStatus?.message || "Vérification..."}
            </p>
          </div>
        </div>

        <section className="panel">
          <h3>Profil intelligent</h3>
          <p className="panel-help">
            Ces préférences servent à générer les notifications intéressantes.
          </p>

          <label>Mots-clés d’intérêt</label>
          <textarea
            rows="3"
            value={preferences.keywords}
            onChange={(e) =>
              setPreferences({ ...preferences, keywords: e.target.value })
            }
            placeholder="sécurité, logiciel, SaaS, supervision..."
          />

          <label>Région préférée</label>
          <input
            value={preferences.region}
            onChange={(e) =>
              setPreferences({ ...preferences, region: e.target.value })
            }
            placeholder="ex : Rabat, Casablanca, Fès, Souss Massa..."
          />

          <label>Caution maximale préférée</label>
          <input
            value={preferences.max_caution}
            onChange={(e) =>
              setPreferences({ ...preferences, max_caution: e.target.value })
            }
            placeholder="ex : 200000"
          />

          <label>Estimation maximale préférée</label>
          <input
            value={preferences.max_estimation || ""}
            onChange={(e) =>
              setPreferences({ ...preferences, max_estimation: e.target.value })
            }
            placeholder="optionnel"
          />

          <label>Catégorie préférée</label>
          <select
            value={preferences.category}
            onChange={(e) =>
              setPreferences({ ...preferences, category: e.target.value })
            }
          >
            <option value="Toutes">Toutes</option>
            {options.categories.map((item) => (
              <option key={item} value={item}>
                {item}
              </option>
            ))}
          </select>

          <label>Procédure préférée</label>
          <select
            value={preferences.procedure_marche}
            onChange={(e) =>
              setPreferences({ ...preferences, procedure_marche: e.target.value })
            }
          >
            <option value="Toutes">Toutes</option>
            {options.procedures.map((item) => (
              <option key={item} value={item}>
                {item}
              </option>
            ))}
          </select>

          <div className="dual-buttons">
            <button onClick={savePreferences} disabled={savingPreferences}>
              {savingPreferences ? "Sauvegarde..." : "Sauvegarder"}
            </button>
            <button className="ghost" onClick={applyPreferencesToSearch}>
              Utiliser comme filtre
            </button>
          </div>
        </section>

        <section className="panel">
          <h3>Recherche</h3>

          <label>Mot-clé</label>
          <input
            value={filters.keyword}
            onChange={(e) => setFilters({ ...filters, keyword: e.target.value })}
            placeholder="sécurité, STEP, supervision..."
          />

          <label>Région souhaitée</label>
          <input
            value={filters.region}
            onChange={(e) => setFilters({ ...filters, region: e.target.value })}
            placeholder="ex : Rabat, Casablanca, Fès, Souss Massa..."
          />

          <label>Date limite à partir de</label>
          <input
            type="date"
            value={filters.dateFrom}
            onChange={(e) => setFilters({ ...filters, dateFrom: e.target.value })}
          />

          <label>Date limite jusqu’à</label>
          <input
            type="date"
            value={filters.dateTo}
            onChange={(e) => setFilters({ ...filters, dateTo: e.target.value })}
          />

          <label>Caution maximale souhaitée</label>
          <input
            value={filters.maxCaution}
            onChange={(e) =>
              setFilters({ ...filters, maxCaution: e.target.value })
            }
            placeholder="ex : 20000"
          />

          <label>Estimation maximale</label>
          <input
            value={filters.maxEstimation}
            onChange={(e) =>
              setFilters({ ...filters, maxEstimation: e.target.value })
            }
            placeholder="optionnel"
          />

          <label>Catégorie</label>
          <select
            value={filters.category}
            onChange={(e) => setFilters({ ...filters, category: e.target.value })}
          >
            <option value="Toutes">Toutes</option>
            {options.categories.map((item) => (
              <option key={item} value={item}>
                {item}
              </option>
            ))}
          </select>

          <label>Procédure</label>
          <select
            value={filters.procedure}
            onChange={(e) =>
              setFilters({ ...filters, procedure: e.target.value })
            }
          >
            <option value="Toutes">Toutes</option>
            {options.procedures.map((item) => (
              <option key={item} value={item}>
                {item}
              </option>
            ))}
          </select>

          <label>Confiance</label>
          <select
            value={filters.confidence}
            onChange={(e) =>
              setFilters({ ...filters, confidence: e.target.value })
            }
          >
            <option value="Tous">Tous</option>
            {options.confidences.map((item) => (
              <option key={item} value={item}>
                {item}
              </option>
            ))}
          </select>

          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={filters.futureOnly}
              onChange={(e) =>
                setFilters({ ...filters, futureOnly: e.target.checked })
              }
            />
            Offres non expirées seulement
          </label>

          <button className="main-search-button" onClick={searchOffers}>
            {loading ? "Recherche..." : "Rechercher"}
          </button>
        </section>
      </aside>

      <main className="main-content">
        <header className="hero">
          <div>
            <span className="tag">Dashboard IA · PMMP Maroc</span>
            <h1>Veille intelligente des marchés publics</h1>
            <p>
              Filtrage par région, dates limites, caution, recommandations proches
              et accès direct aux vraies offres PMMP.
            </p>
          </div>

          <div className="hero-alert">
            <span>🔔</span>
            <strong>{dashboard?.interesting_notifications_count || 0}</strong>
            <p>nouvelles offres intéressantes</p>
          </div>
        </header>

        {error && (
          <div className="error-banner">
            {error}
          </div>
        )}

        <section className="stats-grid">
          <StatCard
            label="Total offres"
            value={dashboard?.total_offres ?? "-"}
            icon="📄"
            accent="blue"
          />
          <StatCard
            label="Offres actives"
            value={dashboard?.active_offres ?? "-"}
            icon="🟢"
            accent="green"
          />
          <StatCard
            label="Caution faible"
            value={dashboard?.low_caution_count ?? "-"}
            icon="💰"
            accent="yellow"
          />
          <StatCard
            label="Notifications"
            value={notifications.length}
            icon="🔔"
            accent="red"
          />
        </section>

        <section className="notifications-section">
          <div className="section-heading">
            <div>
              <h2>Notifications intelligentes</h2>
              <p>
                Nouvelles offres non vues qui correspondent à votre profil.
              </p>
            </div>

            <button className="small-button" onClick={loadNotifications}>
              Actualiser
            </button>
          </div>

          {notifications.length === 0 ? (
            <div className="empty-state">
              Aucune nouvelle offre intéressante pour le moment.
            </div>
          ) : (
            <div className="notifications-grid">
              {notifications.map((item) => (
                <NotificationCard
                  key={item.offer.offer_key}
                  item={item}
                  onSeen={markSeen}
                />
              ))}
            </div>
          )}
        </section>

        <section className="search-context">
          <span>Recherche actuelle</span>
          <p>{activeFiltersText}</p>
        </section>

        <section className="results-layout">
          <div className="results-column">
            <div className="section-heading">
              <div>
                <h2>Résultats directs</h2>
                <p>Offres qui respectent exactement les critères choisis.</p>
              </div>

              <span className="count-pill">{directResults.length}</span>
            </div>

            {loading ? (
              <div className="empty-state">Chargement des offres...</div>
            ) : directResults.length === 0 ? (
              <div className="empty-state">
                Aucune offre ne respecte exactement ces critères.
              </div>
            ) : (
              directResults.map((offer, index) => (
                <OfferCard
                  key={offer.offer_key}
                  offer={offer}
                  title={`Résultat direct ${index + 1}`}
                />
              ))
            )}
          </div>

          <div className="results-column">
            <div className="section-heading">
              <div>
                <h2>Marchés proches</h2>
                <p>Offres recommandées même si tous les critères ne sont pas respectés.</p>
              </div>

              <span className="count-pill">{recommendations.length}</span>
            </div>

            {recommendations.length === 0 ? (
              <div className="empty-state">
                Aucune recommandation proche trouvée.
              </div>
            ) : (
              recommendations.map((item, index) => (
                <OfferCard
                  key={`${item.offer.offer_key}-${index}`}
                  offer={item.offer}
                  title={`Recommandation ${index + 1}`}
                  recommendation={item}
                  compact
                />
              ))
            )}
          </div>
        </section>
      </main>
    </div>
  );
}

export default App;