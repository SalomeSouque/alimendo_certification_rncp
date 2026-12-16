// src/components/analyse/MobileBarcodeScan.jsx
// "Code-barre" tab (maquette M3a): the camera starts on its own and reads
// continuously. Live reading can miss a barcode (focus, light, old phone): the
// shutter takes a photo with the phone's camera app, as in the "Photo" tab
// (recette du 16/12). Importer = photo from the gallery. Torch when the phone has one.

import { useEffect, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import CaptureShell from './CaptureShell.jsx';
import { useBarcodeScanner } from '../useBarcodeScanner';
import { FlashIcon, ImageIcon } from '../icons.jsx';

const NO_CAMERA =
  'La caméra n’est pas disponible dans ce navigateur. Importez une photo du code-barre, ou utilisez l’onglet « Écrire ».';

export default function MobileBarcodeScan() {
  const navigate = useNavigate();
  const {
    status, error, videoRef, cameraAvailable, cameraOn, start, readFile,
    torchAvailable, torchOn, toggleTorch,
  } = useBarcodeScanner((code) => navigate(`/produit/${code}`));
  const fileRef = useRef(null);
  const shutterRef = useRef(null);

  // Continuous reading: the camera opens with the tab (maquette M3a).
  const startRef = useRef(start);
  useEffect(() => {
    if (cameraAvailable) startRef.current();
  }, [cameraAvailable]);

  async function handleFile(e) {
    await readFile(e.target.files?.[0]);
    // Same photo chosen again must trigger a new reading.
    [fileRef, shutterRef].forEach((ref) => { if (ref.current) ref.current.value = ''; });
  }

  const torch = torchAvailable ? (
    <button
      type="button"
      className="capture-round capture-round--right"
      aria-label="Lampe torche"
      aria-pressed={torchOn}
      onClick={toggleTorch}
    >
      <FlashIcon />
    </button>
  ) : null;

  const bottom = (
    <>
      <div className="capture-actions">
        <label className="capture-import">
          <span className="capture-import-icon"><ImageIcon /></span>
          <span aria-hidden="true">Importer</span>
          <input
            ref={fileRef}
            className="sr-only"
            type="file"
            accept="image/*"
            aria-label="Importer une photo du code-barre"
            onChange={handleFile}
            disabled={status === 'decoding'}
          />
        </label>
        <label className="capture-shutter">
          <input
            ref={shutterRef}
            className="sr-only"
            type="file"
            accept="image/*"
            capture="environment"
            aria-label="Prendre en photo le code-barre"
            onChange={handleFile}
            disabled={status === 'decoding'}
          />
        </label>
        <span aria-hidden="true" />
      </div>
      <p className="capture-status capture-status--center" role="status">
        {status === 'scanning' && <><span className="capture-dot" aria-hidden="true" />Lecture automatique… ou prenez une photo</>}
        {status === 'starting' && 'Ouverture de la caméra…'}
        {status === 'decoding' && 'Lecture du code-barre…'}
      </p>
      {error && <p className="capture-error" role="alert">{error}</p>}
      <p className="capture-note">L’image reste sur votre appareil : seuls les chiffres du code-barre sont utilisés.</p>
    </>
  );

  return (
    <CaptureShell tone="dark" title="Scanner un code-barre" topRight={torch} bottom={bottom}>
      {/* The video element must exist (and be displayed) before the camera starts. */}
      <video
        ref={videoRef}
        className="capture-video"
        muted
        playsInline
        aria-label="Aperçu de la caméra"
        hidden={!cameraOn}
      />

      {cameraAvailable ? (
        <>
          <p className="capture-hint">Placez le code-barre dans le cadre, ou prenez-le en photo</p>
          <div className="capture-frame capture-frame--barcode" aria-hidden="true">
            <span /><span /><span /><span />
            {status === 'scanning' && <div className="capture-scanline" />}
          </div>
          {!cameraOn && status !== 'decoding' && (
            <button type="button" className="btn-secondary" onClick={start}>
              Relancer la caméra
            </button>
          )}
        </>
      ) : (
        <p className="capture-message">{NO_CAMERA}</p>
      )}
    </CaptureShell>
  );
}
