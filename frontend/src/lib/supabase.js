import { createClient } from "@supabase/supabase-js";

const supabaseUrl = (process.env.REACT_APP_SUPABASE_URL || "").trim();
const supabaseAnonKey = (process.env.REACT_APP_SUPABASE_ANON_KEY || "").trim();

export const supabase =
  supabaseUrl && supabaseAnonKey
    ? createClient(supabaseUrl, supabaseAnonKey, {
        auth: {
          autoRefreshToken: true,
          persistSession: true,
          detectSessionInUrl: true,
          flowType: "pkce",
        },
      })
    : null;

export const isSupabaseConfigured = () => Boolean(supabaseUrl && supabaseAnonKey);

export function parseOAuthErrorFromUrl() {
  if (typeof window === "undefined") return null;
  const searchParams = new URLSearchParams(window.location.search);
  const hashStr = window.location.hash ? window.location.hash.replace(/^#/, "") : "";
  const hashParams = new URLSearchParams(hashStr);

  const error = searchParams.get("error") || hashParams.get("error");
  const errorCode = searchParams.get("error_code") || hashParams.get("error_code");
  const errorDescription =
    searchParams.get("error_description") || hashParams.get("error_description");

  if (!error && !errorCode && !errorDescription) return null;

  return {
    error,
    errorCode,
    errorDescription: errorDescription
      ? errorDescription.replace(/\+/g, " ")
      : error || "Google sign-in failed.",
  };
}

export function clearOAuthParamsFromUrl() {
  if (typeof window === "undefined") return;
  const url = new URL(window.location.href);
  ["error", "error_code", "error_description", "code", "state"].forEach((k) => {
    url.searchParams.delete(k);
  });
  const hash = url.hash || "";
  if (
    hash.includes("error=") ||
    hash.includes("access_token=") ||
    hash.includes("refresh_token=")
  ) {
    url.hash = "";
  }
  window.history.replaceState({}, document.title, url.pathname + url.search + url.hash);
}
