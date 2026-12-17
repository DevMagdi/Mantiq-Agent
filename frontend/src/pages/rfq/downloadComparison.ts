import type { Comparison } from "@/lib/types";

export function downloadComparison(comparison: Comparison, filename: string): void {
  const header = ["line", "description", "quantity", "uom", ...comparison.columns.map((column) => column.supplier_name)];
  const rows = comparison.rows.map((row) => [
    String(row.line_no),
    row.description,
    row.quantity,
    row.uom,
    ...comparison.columns.map((column) => row.cells.find((cell) => cell.offer_id === column.offer_id)?.unit_price ?? ""),
  ]);
  const totals = ["", "TCO", "", "", ...comparison.columns.map((column) => column.tco_total)];
  const csv = [header, ...rows, totals]
    .map((line) => line.map((cell) => `"${String(cell).replaceAll('"', '""')}"`).join(","))
    .join("\r\n");
  const url = URL.createObjectURL(new Blob([`\uFEFF${csv}`], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}
