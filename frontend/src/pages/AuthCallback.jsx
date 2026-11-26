import React, { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { useAuth } from "../context/AuthContext";
import {
  supabase,
  isSupabaseConfigured,
  parseOAuthErrorFromUrl,
  clearOAuthParamsFromUrl,
} from "../lib/supabase";
import { Loader2 } from "lucide-react";

export default function AuthCallback() {
  const navigate = useNavigate();
  const { syncSupabaseUser } = useAuth();
  const hasProcessed = useRef(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (hasProcessed.current) return;
    hasProcessed.current = true;

    const handleCallback = async () => {
      // 1) Check for OAuth error returned in URL query/hash
      const oauthErr = parseOAuthErrorFromUrl();
      if (oauthErr) {
        const msg =
          oauthErr.errorCode === "bad_oauth_state"
            ? "Google sign-in state expired or could not be verified. Please click 'Continue with Google' again."
            : oauthErr.errorDescription;
        setError(msg);
        toast.error(msg);
        clearOAuthParamsFromUrl();
        setTimeout(() => navigate("/login", { replace: true }), 2500);
        return;
      }

      try {
        if (isSupabaseConfigured() && supabase) {
          // Wait for Supabase client initialization (exchanges ?code= or reads hash)
          const { data, error: sessionErr } = await supabase.auth.getSession();
          if (sessionErr) throw sessionErr;

          if (data?.session?.access_token) {
            localStorage.setItem("js_token", data.session.access_token);
            await syncSupabaseUser(data.session.access_token);
            clearOAuthParamsFromUrl();
            navigate("/dashboard", { replace: true });
            return;
          }
        }

        setError("Could not complete Google authentication. Please sign in again.");
        clearOAuthParamsFromUrl();
        setTimeout(() => navigate("/login", { replace: true }), 2000);
      } catch (e) {
        const msg = e?.message || "Authentication failed. Please try again.";
        setError(msg);
        toast.error(msg);
        clearOAuthParamsFromUrl();
        setTimeout(() => navigate("/login", { replace: true }), 2500);
      }
    };

    handleCallback();
  }, [navigate, syncSupabaseUser]);

  return (
    <div
      className="min-h-screen bg-[#FAFAFA] flex items-center justify-center px-6"
      data-testid="auth-callback"
    >
      <div className="max-w-md w-full border border-[#ECEEF1] bg-white rounded-md p-8 text-center space-y-4">
        {error ? (
          <>
            <div className="eyebrow text-[#FF3B30]">Authentication failed</div>
            <div className="font-heading font-bold text-xl tracking-tight text-[#0A192F]">
              {error}
            </div>
            <Link
              to="/login"
              className="inline-block text-sm font-semibold text-[#0055FF] hover:underline"
            >
              Return to Login →
            </Link>
          </>
        ) : (
          <>
            <Loader2 className="w-8 h-8 animate-spin mx-auto text-[#0055FF]" />
            <div className="eyebrow">Signing you in</div>
            <div className="font-heading font-bold text-xl tracking-tight text-[#0A192F]">
              Finishing authentication…
            </div>
          </>
        )}
      </div>
    </div>
  );
}
