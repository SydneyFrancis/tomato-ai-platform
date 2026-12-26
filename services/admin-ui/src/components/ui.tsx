import { ReactNode, useState } from "react";

export const INPUT = "border rounded px-3 py-2 text-sm";
export const PRIMARY_BUTTON = "px-4 py-2 bg-tomato-500 text-white rounded-lg text-sm hover:bg-tomato-600";
export const DARK_BUTTON = "px-4 py-2 bg-gray-900 text-white rounded text-sm";
export const FORM_CARD = "bg-white border rounded-lg p-4 mb-4 space-y-3";
export const TABLE_CARD = "bg-white rounded-lg shadow-sm border overflow-x-auto";
export const TABLE_HEAD = "bg-gray-50 text-gray-500 text-xs uppercase";

const TONES = {
  green: "bg-green-100 text-green-700",
  yellow: "bg-yellow-100 text-yellow-800",
  red: "bg-red-100 text-red-700",
  gray: "bg-gray-100 text-gray-600",
};

export function Pill({ tone, children }: { tone: keyof typeof TONES; children: ReactNode }) {
  return <span className={`px-2 py-0.5 rounded text-xs font-medium ${TONES[tone]}`}>{children}</span>;
}

export function ErrorText({ children }: { children: string }) {
  return children ? <p role="alert" className="text-red-700 mb-4">{children}</p> : null;
}

/** Runs what a page does with the API and keeps the message if it fails. */
export function useAction() {
  const [err, setErr] = useState("");
  const run = async (action: () => Promise<unknown>) => {
    setErr("");
    try { await action(); } catch (e: any) { setErr(e.message); }
  };
  return { err, run };
}

export const capitalize = (word: string) => word.charAt(0).toUpperCase() + word.slice(1);
