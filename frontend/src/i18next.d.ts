import "i18next";
import type en from "./i18n/locales/en.json";

declare module "i18next" {
  interface CustomTypeOptions {
    defaultNS: "translation";
    resources: {
      translation: typeof en;
      evidence: typeof import("./i18n/evidence").evidence;
      experiments: typeof import("./i18n/experiments").en;
      validations: typeof import("./i18n/validations").en;
    };
  }
}
