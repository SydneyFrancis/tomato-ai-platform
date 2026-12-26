import { ReactNode } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";
import Layout from "./components/Layout";
import AcceptLink from "./pages/AcceptLink";
import Dashboard from "./pages/Dashboard";
import Evals from "./pages/Evals";
import Experiments from "./pages/Experiments";
import Login from "./pages/Login";
import Playground from "./pages/Playground";
import Pricing from "./pages/Pricing";
import Prompts from "./pages/Prompts";
import TeamDetail from "./pages/TeamDetail";
import Teams from "./pages/Teams";
import Users from "./pages/Users";
import { SessionProvider, useSession } from "./session";

function SignedIn({ children }: { children: ReactNode }) {
  const { user, loading } = useSession();
  const location = useLocation();
  if (loading) return <p className="p-6 text-gray-400">Loading...</p>;
  if (!user) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  return <>{children}</>;
}

/** Everything here belongs to one tenant, so people without a team go to the Teams page, which explains that. */
function InTenant({ children }: { children: ReactNode }) {
  return useSession().can("read") ? <>{children}</> : <Navigate to="/teams" replace />;
}

function AdminOnly({ children }: { children: ReactNode }) {
  return useSession().platformAdmin ? <>{children}</> : <Navigate to="/teams" replace />;
}

export default function App() {
  return (
    <BrowserRouter>
      <SessionProvider>
        <Routes>
          <Route path="/login" element={<Login />} />
          <Route path="/accept" element={<AcceptLink />} />
          <Route element={<SignedIn><Layout /></SignedIn>}>
            <Route path="/" element={<InTenant><Dashboard /></InTenant>} />
            <Route path="/teams" element={<Teams />} />
            <Route path="/teams/:tenantId" element={<TeamDetail />} />
            <Route path="/pricing" element={<InTenant><Pricing /></InTenant>} />
            <Route path="/prompts" element={<InTenant><Prompts /></InTenant>} />
            <Route path="/evals" element={<InTenant><Evals /></InTenant>} />
            <Route path="/experiments" element={<InTenant><Experiments /></InTenant>} />
            <Route path="/playground" element={<InTenant><Playground /></InTenant>} />
            <Route path="/users" element={<AdminOnly><Users /></AdminOnly>} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Route>
        </Routes>
      </SessionProvider>
    </BrowserRouter>
  );
}
