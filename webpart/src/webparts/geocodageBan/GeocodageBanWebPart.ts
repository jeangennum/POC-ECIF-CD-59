import * as React from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { Version } from '@microsoft/sp-core-library';
import {
  type IPropertyPaneConfiguration, PropertyPaneTextField, PropertyPaneToggle
} from '@microsoft/sp-property-pane';
import { BaseClientSideWebPart } from '@microsoft/sp-webpart-base';
import { AadHttpClient, SPHttpClient } from '@microsoft/sp-http';

import * as strings from 'GeocodageBanWebPartStrings';
import GeocodageBan, { type IGeocodageBanProps } from './components/GeocodageBan';
import { ApiGeocodage, type Requeteur } from './services/ApiGeocodage';

export interface IGeocodageBanWebPartProps {
  urlApi: string;
  ressourceApi: string;
  dossierResultats: string;
  iaDisponible: boolean;
  qpvDisponible: boolean;
}

export default class GeocodageBanWebPart extends BaseClientSideWebPart<IGeocodageBanWebPartProps> {
  private _root: Root | undefined;
  private _api: ApiGeocodage | undefined;
  private _cleApi: string = '';

  /** Client authentifié Entra ID (AadHttpClient), recréé si l'URL ou la ressource change. */
  private async _client(): Promise<ApiGeocodage | undefined> {
    const { urlApi, ressourceApi } = this.properties;
    if (!urlApi || !ressourceApi) {
      return undefined;
    }
    const cle = `${urlApi}|${ressourceApi}`;
    if (this._api && cle === this._cleApi) {
      return this._api;
    }
    const aad = await this.context.aadHttpClientFactory.getClient(ressourceApi.trim());
    // SharePoint ne donne le vrai motif (code AADSTS...) qu'au premier echec de jeton,
    // puis repond seulement "Token request previously failed" : on garde le premier.
    let premiereErreur = '';
    const requeteur: Requeteur = async (url, init) => {
      try {
        return await (aad.fetch(url, AadHttpClient.configurations.v1, init) as unknown as Promise<Response>);
      } catch (e) {
        const message = (e as Error).message || String(e);
        console.error('[Geocodage BAN] echec AadHttpClient pour la ressource', ressourceApi, e);
        if (!premiereErreur) {
          premiereErreur = message;
        }
        throw new Error(`jeton Entra ID refusé pour « ${ressourceApi.trim()} » : ${premiereErreur}`);
      }
    };
    this._api = new ApiGeocodage(/^https?:\/\//i.test(urlApi.trim()) ? urlApi.trim() : `https://${urlApi.trim()}`, requeteur);
    this._cleApi = cle;
    return this._api;
  }

  /** Dépose un fichier dans la bibliothèque configurée, avec les droits de l'utilisateur connecté. */
  private _enregistrer = async (nom: string, contenu: Blob): Promise<string> => {
    const dossier = this.properties.dossierResultats.replace(/'/g, "''");
    const web = this.context.pageContext.web.absoluteUrl;
    const url = `${web}/_api/web/GetFolderByServerRelativePath(decodedurl='${encodeURIComponent(dossier)}')` +
      `/Files/AddUsingPath(decodedurl='${encodeURIComponent(nom.replace(/'/g, "''"))}',overwrite=true)`;
    const rep = await this.context.spHttpClient.post(url, SPHttpClient.configurations.v1, { body: contenu });
    if (!rep.ok) {
      throw new Error(`Enregistrement dans SharePoint impossible (${rep.status}) : vérifiez la bibliothèque ` +
        'configurée et vos droits d’écriture.');
    }
    const f: { ServerRelativeUrl: string } = await rep.json();
    return `${new URL(web).origin}${f.ServerRelativeUrl}`;
  };

  public render(): void {
    this._client().then(api => {
      const element: React.ReactElement<IGeocodageBanProps> = React.createElement(GeocodageBan, {
        api,
        iaDisponible: this.properties.iaDisponible,
        qpvDisponible: this.properties.qpvDisponible,
        enregistrer: this.properties.dossierResultats ? this._enregistrer : undefined
      });
      if (!this._root) {
        this._root = createRoot(this.domElement);
      }
      this._root.render(element);
    }).catch((e: Error) => {
      this.domElement.textContent = `Géocodage : connexion au service impossible (${e.message}).`;
    });
  }

  protected onDispose(): void {
    this._root?.unmount();
  }

  protected get dataVersion(): Version {
    return Version.parse('1.0');
  }

  protected get disableReactivePropertyChanges(): boolean {
    return true;   // l'URL du service n'est prise en compte qu'à la validation du volet
  }

  protected getPropertyPaneConfiguration(): IPropertyPaneConfiguration {
    return {
      pages: [{
        header: { description: strings.PropertyPaneDescription },
        groups: [
          {
            groupName: strings.GroupeService,
            groupFields: [
              PropertyPaneTextField('urlApi', { label: strings.UrlApiLabel, description: strings.UrlApiDescription }),
              PropertyPaneTextField('ressourceApi', {
                label: strings.RessourceApiLabel, description: strings.RessourceApiDescription
              }),
              PropertyPaneTextField('dossierResultats', {
                label: strings.DossierLabel, description: strings.DossierDescription
              })
            ]
          },
          {
            groupName: strings.GroupeOptions,
            groupFields: [
              PropertyPaneToggle('iaDisponible', { label: strings.IaLabel }),
              PropertyPaneToggle('qpvDisponible', { label: strings.QpvLabel })
            ]
          }
        ]
      }]
    };
  }
}
