/** Where the IncidentPilot API is. Set API_ORIGIN to use another server. */
export const API_ORIGIN = (
  process.env.API_ORIGIN ?? "https://13-210-133-51.sslip.io"
).replace(/\/$/, "");
