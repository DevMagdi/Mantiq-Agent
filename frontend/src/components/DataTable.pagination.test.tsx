import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import "@/i18n";
import { DataTable } from "./DataTable";
import type { ColumnDef } from "@tanstack/react-table";

/** A list longer than a page has to say where the reader is, and move. */
type Row = { name: string };
const rows: Row[] = Array.from({ length: 25 }, (_, index) => ({ name: `Supplier ${String(index + 1).padStart(2, "0")}` }));
const columns: ColumnDef<Row, unknown>[] = [{ accessorKey: "name", header: "Supplier" }];

describe("DataTable pagination", () => {
  it("shows one page of a long list and moves to the next", () => {
    render(<DataTable data={rows} columns={columns} searchPlaceholder="suppliers" />);
    expect(screen.getByText("Supplier 01")).toBeTruthy();
    expect(screen.queryByText("Supplier 11")).toBeNull();
    expect(screen.getByText("25 / 25")).toBeTruthy();
    expect(screen.getByText("صفحة 1 من 3")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "التالي" }));
    expect(screen.queryByText("Supplier 01")).toBeNull();
    expect(screen.getByText("Supplier 11")).toBeTruthy();
    expect(screen.getByText("صفحة 2 من 3")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "التالي" }));
    expect(screen.getByText("Supplier 25")).toBeTruthy();
    expect(screen.getByText("25 / 25")).toBeTruthy();
  });

  it("goes back to the first page when the search changes the list", () => {
    render(<DataTable data={rows} columns={columns} searchPlaceholder="suppliers" />);
    fireEvent.click(screen.getByRole("button", { name: "التالي" }));
    expect(screen.getByText("صفحة 2 من 3")).toBeTruthy();
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "Supplier 2" } });
    // "Supplier 2" matches 20..25: 6 rows, one page, no pager, and the page counter is gone.
    expect(screen.queryByText(/صفحة/)).toBeNull();
    expect(screen.getByText("6 / 25")).toBeTruthy();
    expect(screen.getByText("Supplier 20")).toBeTruthy();
  });
});
