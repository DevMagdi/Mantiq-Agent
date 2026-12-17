import { cn } from "@/components/ui";

export function Figure({ label, value, tone = "muted" }: { label: string; value: string; tone?: "gold" | "danger" | "muted" }) {
  return (
    <div>
      <p className="text-2xs text-ink-subtle">{label}</p>
      <p
        className={cn(
          "mt-0.5 tabular text-sm font-semibold",
          tone === "gold" ? "text-[color:var(--gold-300)]" : tone === "danger" ? "text-[color:var(--danger-ink)]" : "text-ink",
        )}
      >
        {value}
      </p>
    </div>
  );
}
