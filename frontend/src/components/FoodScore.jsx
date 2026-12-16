// src/components/FoodScore.jsx
// Displays an AlimentDetail (score, badges, alternatives, disclaimers).
// Shared by the three score paths: search (/aliment/:id), barcode
// (/produit/:code) and, at step 4, the photo result.
// Every medical wording comes from the API (validated texts in
// backend/app/core/disclaimers.py): nothing medical is written here.

import { useState } from 'react';
import { Link } from 'react-router-dom';
import ScoreBar from './ScoreBar';
import { MOBILE_QUERY } from '../config/breakpoints';
import { useMediaQuery } from './useMediaQuery';
import './FoodScore.css';

const FALLBACK_IMAGE = '/assets/couvert.svg';

// Number of nutrients used by the score (score-referentiel.md, COEFS).
const SCORED_NUTRIENTS = 23;

/**
 * Why there is no score, in plain words, under the validated API message.
 * Data explanation only (score-referentiel.md § 5): no medical wording here.
 * The "no nutritional intake" cause (water, plain tea…) is already explicit in the API message.
 * @param {{ score: object, isPackaged: boolean }} props
 */
function UnavailableHelp({ score, isPackaged }) {
  if (!score.causes?.includes('completude_insuffisante') || score.causes.includes('hors_perimetre')) {
    return null;
  }
  const known = score.parametres_utilises;
  const knownText = (n) => (n === 0 ? 'aucun n’est connu' : n === 1 ? 'un seul est connu' : `seuls ${n} sont connus`);
  return (
    <div className="score-unavailable-help">
      <p>
        Le score s’appuie sur {SCORED_NUTRIENTS} nutriments.
        {Number.isInteger(known) && ` Pour cet aliment, ${knownText(known)}.`}
        {' '}En dessous de la moitié, un score serait trompeur : nous préférons ne pas en afficher.
      </p>
      {isPackaged && (
        <p>
          C’est fréquent pour les produits emballés : leur étiquette n’indique que quelques nutriments.
          La version de base de l’aliment (par exemple « yaourt nature » ou « cacao en poudre ») est souvent mieux renseignée.
        </p>
      )}
      <Link to="/recherche" className="btn-secondary btn-small">Rechercher un aliment</Link>
    </div>
  );
}

function FoodImage({ food, className }) {
  // Remote image (Open Food Facts) that fails to load: fall back to the pictogram.
  const [broken, setBroken] = useState(false);
  if (food.url_image && !broken) {
    return <img className={className} src={food.url_image} alt="" loading="lazy" onError={() => setBroken(true)} />;
  }
  return <img className={`${className} food-img--placeholder`} src={FALLBACK_IMAGE} alt="" aria-hidden="true" />;
}

/** @param {{ score: object, showVerdict?: boolean, isPackaged?: boolean }} props - phones show the verdict under the name instead */
function ScoreCard({ score, showVerdict = true, isPackaged = false }) {
  return (
    <div className="score-card">
      <p className="kicker">Potentiel inflammatoire estimé</p>
      {score.disponible ? (
        <>
          <ScoreBar level={score.niveau} label={score.libelle} />
          <div className="score-scale" aria-hidden="true">
            <span>Anti-inflammatoire</span>
            <span>Neutre</span>
            <span>Pro-inflammatoire</span>
          </div>
          {showVerdict && <p className="score-verdict">{score.libelle}</p>}
        </>
      ) : (
        <>
          <p className="score-unavailable">{score.message}</p>
          <UnavailableHelp score={score} isPackaged={isPackaged} />
        </>
      )}
    </div>
  );
}

/**
 * @param {{ detail: object, categoryName?: string, titleLevel?: 1|2 }} props
 *   detail: AlimentDetail returned by /score/aliment/{id}, /score/code-barre/{code} or /ai/vision
 *   titleLevel: 2 when the page already has its own h1 (photo result)
 */
export default function FoodScore({ detail, categoryName, titleLevel = 1 }) {
  const Title = titleLevel === 2 ? 'h2' : 'h1';
  const SectionTitle = titleLevel === 2 ? 'h3' : 'h2';
  const { aliment, score, badges = [], alternatives = [] } = detail;
  const shownBadges = badges.filter((b) => b.libelle);
  const kicker = aliment.source === 'OFF' ? 'Produit emballé' : categoryName;
  // Phones (maquette M4a): picture beside the name, verdict under the name.
  const isMobile = useMediaQuery(MOBILE_QUERY);
  const verdictUnderName = isMobile && score.disponible;

  return (
    <article className="food-score" aria-labelledby="food-title">
      <div className="top-row">
        <div className="col-left">
          <FoodImage food={aliment} className="food-img" />
        </div>

        <div className="col-right">
          {kicker && <p className="food-kicker">{kicker}</p>}
          <Title className="food-title" id="food-title">{aliment.nom}</Title>
          {verdictUnderName && <p className="food-verdict">{score.libelle}</p>}

          <ScoreCard score={score} showVerdict={!verdictUnderName} isPackaged={aliment.source === 'OFF'} />

          {shownBadges.length > 0 && (
            <ul className="tags food-badges" aria-label="Repères nutritionnels">
              {shownBadges.map((b) => (
                <li key={b.nutriment} className="tag pos">{b.libelle}</li>
              ))}
            </ul>
          )}

          <p className="doc-line">
            Pour plus d'information sur la lecture du score,{' '}
            <Link to="/en-savoir-plus">consulter la documentation</Link>.
          </p>

          <div className="disclaimer-card">
            {/* "Score indicatif…" goes next to every score shown: hidden only when there is none at all. */}
            {(score.disponible || alternatives.length > 0) && <p><b>{detail.disclaimer}</b></p>}
            <p>{detail.citation_source}</p>
            <p className="disclaimer-mention">{detail.mention_projet_etudiant}</p>
          </div>
        </div>
      </div>

      {alternatives.length > 0 && (
        <section className="alternatives" aria-labelledby="alternatives-title">
          <div className="divider" />
          <SectionTitle className="compare-title" id="alternatives-title">{detail.libelle_alternatives}</SectionTitle>
          <ul className="cards">
            {alternatives.map(({ aliment: alt, score: altScore }) => (
              <li key={alt.id_aliment ?? alt.nom} className="food-card">
                <Link to={`/aliment/${alt.id_aliment}`} className="food-card-link">
                  <FoodImage food={alt} className="food-card-img" />
                  <div className="body">
                    <span className="name">{alt.nom}</span>
                    {altScore.disponible && (
                      <>
                        <ScoreBar level={altScore.niveau} label={altScore.libelle} mini />
                        <span className="food-card-level">{altScore.libelle}</span>
                      </>
                    )}
                  </div>
                </Link>
              </li>
            ))}
          </ul>
          <p className="alternatives-chat">
            Une question sur ces aliments ? <Link to="/chatbot">Poser une question</Link>
          </p>
        </section>
      )}
    </article>
  );
}