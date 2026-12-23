import { useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { api } from "../api";
import AuthCard, { AuthField } from "../components/AuthCard";
import { useSession } from "../session";

export default function AcceptLink() {
  const { setUser } = useSession();
  const navigate = useNavigate();
  // From the router, so pasting a newer link into this tab is noticed.
  const token = new URLSearchParams(useLocation().hash.slice(1)).get("token") ?? "";
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");

  const submit = async () => {
    if (password !== again) throw new Error("The passwords do not match");
    setUser(await api.acceptLink(token, password));
    navigate("/", { replace: true });
  };

  return (
    <AuthCard title="Choose your password" button="Save and sign in" onSubmit={submit}>
      <AuthField label="New password" type="password" autoComplete="new-password" value={password} onChange={setPassword} hint="At least 12 characters" />
      <AuthField label="Repeat password" type="password" autoComplete="new-password" value={again} onChange={setAgain} />
    </AuthCard>
  );
}
