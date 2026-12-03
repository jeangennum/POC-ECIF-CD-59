/**
 * Harnais de developpement : la web part hors de SharePoint, branchee sur
 * backend/serveur_local.py (meme origine, fetch sans jeton).
 *   npm run harnais   puis   python backend/serveur_local.py --statique webpart/harnais
 */
import * as React from 'react';
import { createRoot } from 'react-dom/client';
import { initializeIcons } from '@fluentui/react';
import GeocodageBan from '../src/webparts/geocodageBan/components/GeocodageBan';
import { ApiGeocodage } from '../src/webparts/geocodageBan/services/ApiGeocodage';

initializeIcons();
const api = new ApiGeocodage(window.location.origin, (url, init) => fetch(url, init));
createRoot(document.getElementById('racine') as HTMLElement).render(
  <GeocodageBan api={api} iaDisponible={true} qpvDisponible={true} />
);
