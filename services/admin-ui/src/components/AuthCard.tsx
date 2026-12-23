import { FormEvent, ReactNode, useState } from "react";

interface Props {
  title: string;
  button: string;
  footer?: string;
  /** Throw to show an error under the fields. */
  onSubmit: () => Promise<void>;
  children: ReactNode;
}

export default function AuthCard({ title, button, footer, onSubmit, children }: Props) {
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setErr("");
    setBusy(true);
    try {
      await onSubmit();
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="min-h-screen flex items-center justify-center bg-gray-50 p-4">
      <form onSubmit={submit} className="w-full max-w-sm bg-white border rounded-lg shadow-sm p-6 space-y-4">
        <div>
          <p className="text-xl font-bold tracking-tight"><span className="text-tomato-600">Tomato</span> AI</p>
          <h1 className="text-sm text-gray-600 mt-1">{title}</h1>
        </div>
        {children}
        {err && <p role="alert" className="text-sm text-red-700">{err}</p>}
        <button disabled={busy} className="w-full px-4 py-2 bg-tomato-600 text-white rounded-lg text-sm font-medium hover:bg-tomato-700 disabled:opacity-60">
          {busy ? "Please wait..." : button}
        </button>
        {footer && <p className="text-xs text-gray-500">{footer}</p>}
      </form>
    </main>
  );
}

interface FieldProps {
  label: string;
  type: "email" | "password";
  autoComplete: string;
  value: string;
  onChange: (value: string) => void;
  hint?: string;
}

export function AuthField({ label, hint, onChange, ...input }: FieldProps) {
  return (
    <label className="block text-sm text-gray-700">
      {label}
      <input {...input} required onChange={(e) => onChange(e.target.value)}
        className="mt-1 w-full border rounded px-3 py-2 text-sm" />
      {hint && <span className="text-xs text-gray-500">{hint}</span>}
    </label>
  );
}
