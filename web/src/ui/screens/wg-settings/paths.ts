// The addresses of the settings of a workgroup (06-web.md section 8): the page, and the list pages below it.
export const wgSettingsPath = (org: string, wg: string): string =>
  `/o/${encodeURIComponent(org)}/w/${encodeURIComponent(wg)}/settings`;
export const wgLogsPath = (org: string, wg: string): string => `${wgSettingsPath(org, wg)}/logs`;
export const wgProfilesPath = (org: string, wg: string): string => `${wgSettingsPath(org, wg)}/profiles`;
