import { createContext, ReactNode, useContext, useEffect, useState } from "react";
import { api, Permission, PLATFORM, Profile, setShownTenant, SIGNED_OUT_EVENT, TENANT_CHANGED_EVENT } from "./api";

interface Session {
  user: Profile | null;
  loading: boolean;
  setUser: (user: Profile | null) => void;
  /** Shown above every page, for example after a switch in another tab. */
  notice: string;
  /** Without a team: on the tenant this session is for. Only decides what to show; the server checks every request. */
  can: (permission: Permission, tenantId?: number) => boolean;
  /** An admin whose session covers all teams, which is what users, pricing and new teams need. */
  platformAdmin: boolean;
}

const SessionContext = createContext<Session>(null!);

export const useSession = () => useContext(SessionContext);

export function SessionProvider({ children }: { children: ReactNode }) {
  const [user, setProfile] = useState<Profile | null>(null);
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(true);

  const setUser = (next: Profile | null) => {
    setShownTenant(next?.tenant_id ?? null);
    setNotice("");
    setProfile(next);
  };

  useEffect(() => {
    const signedOut = () => setUser(null);
    window.addEventListener(SIGNED_OUT_EVENT, signedOut);
    // Roles, or the tenant (switched in another tab), may have changed while this tab was in the background.
    const refresh = () => api.me().then(setUser).catch(() => {});
    const tenantChanged = () => refresh().then(() => setNotice("You switched team in another tab. Nothing was saved."));
    window.addEventListener("focus", refresh);
    window.addEventListener(TENANT_CHANGED_EVENT, tenantChanged);
    refresh().finally(() => setLoading(false));
    return () => {
      window.removeEventListener(SIGNED_OUT_EVENT, signedOut);
      window.removeEventListener("focus", refresh);
      window.removeEventListener(TENANT_CHANGED_EVENT, tenantChanged);
    };
  }, []);

  const can = (permission: Permission, tenantId = user?.tenant_id) => {
    if (!user || user.tenant_id === null || tenantId == null) return false;
    if (![PLATFORM, tenantId].includes(user.tenant_id)) return false;
    return user.is_admin || [tenantId, PLATFORM].some((t) => user.permissions[t]?.includes(permission));
  };

  const platformAdmin = !!user?.is_admin && user.tenant_id === PLATFORM;

  return <SessionContext.Provider value={{ user, loading, setUser, notice, can, platformAdmin }}>{children}</SessionContext.Provider>;
}
