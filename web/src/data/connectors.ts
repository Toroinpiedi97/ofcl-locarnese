/**
 * Registro canonico dei 19 connettori web comunali del Distretto di Locarno.
 * Derivato 1:1 da registry/comuni.yaml (UST 5091..5399).
 */

export type CmsFamilyCode =
  | "ASSOLO"
  | "WORDPRESS"
  | "JOOMLA"
  | "CUSTOM_PHP"
  | "CITY_LOCARNO";

export interface ConnectorRegistryEntry {
  ust_code: number;
  slug: string;
  cms_family: CmsFamilyCode;
  cms_label: string;
  crawl_delay_s: number;
  acquisition_mode: "CRAWLER" | "MANUAL_UPLOAD";
}

export const CONNECTOR_REGISTRY: Record<number, ConnectorRegistryEntry> = {
  5091: { ust_code: 5091, slug: "ascona", cms_family: "ASSOLO", cms_label: "Assolo.net", crawl_delay_s: 30, acquisition_mode: "CRAWLER" },
  5096: { ust_code: 5096, slug: "brione-sopra-minusio", cms_family: "ASSOLO", cms_label: "Assolo.net", crawl_delay_s: 30, acquisition_mode: "CRAWLER" },
  5097: { ust_code: 5097, slug: "brissago", cms_family: "WORDPRESS", cms_label: "WordPress", crawl_delay_s: 5, acquisition_mode: "CRAWLER" },
  5108: { ust_code: 5108, slug: "gordola", cms_family: "ASSOLO", cms_label: "Assolo.net", crawl_delay_s: 30, acquisition_mode: "CRAWLER" },
  5112: { ust_code: 5112, slug: "lavertezzo", cms_family: "JOOMLA", cms_label: "Joomla (jDownloads)", crawl_delay_s: 5, acquisition_mode: "CRAWLER" },
  5113: { ust_code: 5113, slug: "locarno", cms_family: "CITY_LOCARNO", cms_label: "Città di Locarno (Metadati + Upload)", crawl_delay_s: 10, acquisition_mode: "MANUAL_UPLOAD" },
  5115: { ust_code: 5115, slug: "losone", cms_family: "ASSOLO", cms_label: "Assolo.net", crawl_delay_s: 30, acquisition_mode: "CRAWLER" },
  5117: { ust_code: 5117, slug: "mergoscia", cms_family: "ASSOLO", cms_label: "Assolo.net", crawl_delay_s: 30, acquisition_mode: "CRAWLER" },
  5118: { ust_code: 5118, slug: "minusio", cms_family: "ASSOLO", cms_label: "Assolo.net", crawl_delay_s: 30, acquisition_mode: "CRAWLER" },
  5120: { ust_code: 5120, slug: "muralto", cms_family: "ASSOLO", cms_label: "Assolo.net", crawl_delay_s: 30, acquisition_mode: "CRAWLER" },
  5121: { ust_code: 5121, slug: "orselina", cms_family: "CUSTOM_PHP", cms_label: "Custom PHP (&rif=)", crawl_delay_s: 5, acquisition_mode: "CRAWLER" },
  5125: { ust_code: 5125, slug: "ronco-sopra-ascona", cms_family: "WORDPRESS", cms_label: "WordPress", crawl_delay_s: 5, acquisition_mode: "CRAWLER" },
  5131: { ust_code: 5131, slug: "tenero-contra", cms_family: "ASSOLO", cms_label: "Assolo.net", crawl_delay_s: 30, acquisition_mode: "CRAWLER" },
  5136: { ust_code: 5136, slug: "onsernone", cms_family: "ASSOLO", cms_label: "Assolo.net", crawl_delay_s: 30, acquisition_mode: "CRAWLER" },
  5138: { ust_code: 5138, slug: "cugnasco-gerra", cms_family: "ASSOLO", cms_label: "Assolo.net", crawl_delay_s: 30, acquisition_mode: "CRAWLER" },
  5396: { ust_code: 5396, slug: "terre-di-pedemonte", cms_family: "ASSOLO", cms_label: "Assolo.net", crawl_delay_s: 30, acquisition_mode: "CRAWLER" },
  5397: { ust_code: 5397, slug: "centovalli", cms_family: "WORDPRESS", cms_label: "WordPress", crawl_delay_s: 10, acquisition_mode: "CRAWLER" },
  5398: { ust_code: 5398, slug: "gambarogno", cms_family: "ASSOLO", cms_label: "Assolo.net", crawl_delay_s: 30, acquisition_mode: "CRAWLER" },
  5399: { ust_code: 5399, slug: "verzasca", cms_family: "ASSOLO", cms_label: "Assolo.net", crawl_delay_s: 30, acquisition_mode: "CRAWLER" },
};
