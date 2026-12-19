import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import "@/i18n";
import { DataTable } from "./DataTable";
import type { ColumnDef } from "@tanstack/react-table";

/** The table's own search box must actually filter: a box that swallows typing is worse than none. */
type Row = { name: string; country: string };
const rows: Row[] = [
  { name: "Al-Nasr Oil Blending", country: "EG" },
  { name: "Delta Steel Rolling", country: "EG" },
  { name: "Anatolia Bearings", country: "TR" },
];
const columns: ColumnDef<Row, unknown>[] = [
  { accessorKey: "name", header: "Supplier" },
  { accessorKey: "country", header: "Country" },
];

describe("DataTable search", () => {
  it("filters the rows it shows", () => {
    render(<DataTable data={rows} columns={columns} searchPlaceholder="suppliers" />);
    expect(screen.getByText("Delta Steel Rolling")).toBeTruthy();
    const box = screen.getByRole("searchbox");
    fireEvent.change(box, { target: { value: "delta" } });
    expect(screen.queryByText("Delta Steel Rolling")).toBeTruthy();
    expect(screen.queryByText("Anatolia Bearings")).toBeNull();
    expect(screen.queryByText("Al-Nasr Oil Blending")).toBeNull();
  });
});
