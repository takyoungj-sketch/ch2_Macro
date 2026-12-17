import { COLLECTIVE_SHARE_NOTICE } from "../constants/shareNotice";

/** 집합상가·집합공장 지분 거래 안내. 늘 보이는 글 — 접거나 닫지 않는다. */
export default function ShareNotice({ mobile = false, className }: { mobile?: boolean; className?: string }) {
  const base = mobile
    ? "ch2-field-note"
    : "text-xs text-amber-700 dark:text-amber-300 bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-800 rounded px-2 py-1";
  return <p className={className ? `${base} ${className}` : base}>{COLLECTIVE_SHARE_NOTICE}</p>;
}
