import { Role } from "../api";
import { capitalize } from "./ui";

const ROLES: Role[] = ["viewer", "member", "owner"];

interface Props {
  label: string;
  value: Role | "";
  allowNone?: boolean;
  onChange: (role: Role | "") => void;
}

export default function RoleSelect({ label, value, allowNone, onChange }: Props) {
  return (
    <select aria-label={label} value={value} onChange={(e) => onChange(e.target.value as Role | "")}
      className="border rounded px-2 py-1 text-sm bg-white">
      {allowNone && <option value="">No access</option>}
      {ROLES.map((r) => <option key={r} value={r}>{capitalize(r)}</option>)}
    </select>
  );
}
