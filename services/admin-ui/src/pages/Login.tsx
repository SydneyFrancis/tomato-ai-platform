import { useState } from "react";
import { Navigate, useLocation } from "react-router-dom";
import { api } from "../api";
import AuthCard, { AuthField } from "../components/AuthCard";
import { useSession } from "../session";

export default function Login() {
  const { user, loading, setUser } = useSession();
  const location = useLocation();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");

  if (loading) return null;
  if (user) return <Navigate to={location.state?.from ?? "/"} replace />;

  return (
    <AuthCard title="Sign in to the portal" button="Sign in" footer="No account, or forgot your password? Ask an admin for a link."
      onSubmit={async () => setUser(await api.login(email, password))}>
      <AuthField label="Email" type="email" autoComplete="username" value={email} onChange={setEmail} />
      <AuthField label="Password" type="password" autoComplete="current-password" value={password} onChange={setPassword} />
    </AuthCard>
  );
}
