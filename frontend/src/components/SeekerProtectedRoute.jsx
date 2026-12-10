import { Navigate, useLocation } from "react-router-dom";

function isSeekerTokenValid() {
  if (typeof window === "undefined") return false;
  const token = localStorage.getItem("vish_seeker_token");
  if (!token) return false;
  try {
    const parts = token.split(".");
    if (parts.length !== 3) return true;
    const payload = JSON.parse(atob(parts[1]));
    if (payload.exp && Date.now() >= payload.exp * 1000) {
      localStorage.removeItem("vish_seeker_token");
      localStorage.removeItem("vish_seeker_data");
      return false;
    }
    return true;
  } catch {
    return true;
  }
}

/**
 * Auth guard for private job-seeker routes so unauthenticated requests
 * and crawlers are redirected cleanly to /jobs/login.
 */
export default function SeekerProtectedRoute({ children }) {
  const location = useLocation();

  if (!isSeekerTokenValid()) {
    const redirectTarget = `${location.pathname}${location.search || ""}`;
    return (
      <Navigate
        to={`/jobs/login?redirect=${encodeURIComponent(redirectTarget)}`}
        replace
      />
    );
  }

  return children;
}
