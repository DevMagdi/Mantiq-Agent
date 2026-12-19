import {
  flexRender,
  getCoreRowModel,
  getFilteredRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type SortingState,
} from "@tanstack/react-table";
import { ArrowDown, ArrowUp, ChevronsUpDown, Search } from "lucide-react";
import { useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "./ui";

export type DataTableProps<T> = {
  data: T[];
  columns: ColumnDef<T, unknown>[];
  searchPlaceholder?: string;
  toolbar?: ReactNode;
  empty?: ReactNode;
  dense?: boolean;
  initialSorting?: SortingState;
  onRowClick?: (row: T) => void;
  getRowId?: (row: T) => string;
  /** Extra DOM attributes for a rendered row, so a caller can expose the row's own identity. */
  rowAttributes?: (row: T) => Record<string, string>;
  searchable?: boolean;
  /** Rows per page. A list longer than this gets a pager instead of one endless scroll. */
  pageSize?: number;
};

/**
 * Dense, keyboard-usable table built on TanStack Table.
 * Columns are virtualisation-friendly (fixed row heights) and every numeric cell uses tabular figures.
 */
export function DataTable<T>({
  data,
  columns,
  searchPlaceholder,
  toolbar,
  empty,
  dense = true,
  initialSorting = [],
  onRowClick,
  getRowId,
  rowAttributes,
  searchable = true,
  pageSize = 10,
}: DataTableProps<T>) {
  const { t } = useTranslation();
  const [sorting, setSorting] = useState<SortingState>(initialSorting);
  const [filter, setFilter] = useState("");
  const [page, setPage] = useState(1);

  const table = useReactTable({
    data,
    columns,
    state: { sorting, globalFilter: filter },
    onSortingChange: setSorting,
    onGlobalFilterChange: setFilter,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
    getRowId: getRowId ? (row) => getRowId(row) : undefined,
    globalFilterFn: "includesString",
  });

  // `table` is a stable instance in TanStack v8, so memoising its row model on `[table]` pinned the
  // first render's rows: sorting and the search box moved the state and the table never moved with
  // it. Ask for the row model on each render instead.
  const rows = table.getRowModel().rows;
  // The suppliers screen holds all 25 rows and showed no pager at all: one long scroll with no way
  // to tell where you are. Every list longer than a page gets numbered pages here, in the table
  // itself, so the fix covers every screen that uses it.
  const pageCount = Math.max(1, Math.ceil(rows.length / pageSize));
  const current = Math.min(Math.max(page, 1), pageCount);
  const visible = rows.length > pageSize ? rows.slice((current - 1) * pageSize, current * pageSize) : rows;

  return (
    <div className="flex min-h-0 flex-col">
      {(searchable || toolbar) && (
        <div className="flex flex-wrap items-center gap-2 border-b border-line px-3 py-2">
          {searchable ? (
            <label className="flex flex-1 items-center gap-2 rounded-md border border-line bg-surface px-2 py-1.5 focus-within:border-gold">
              <Search className="size-4 text-ink-subtle" aria-hidden />
              <input
                value={filter}
                onChange={(event) => {
                  setFilter(event.target.value);
                  setPage(1);
                }}
                placeholder={searchPlaceholder ?? t("common.search")}
                /* The label around this input holds only an icon, so the placeholder was the sole
                   name a screen reader had, and a placeholder is not a label. */
                aria-label={searchPlaceholder ?? t("common.search")}
                type="search"
                className="w-full bg-transparent text-sm text-ink placeholder:text-ink-subtle focus:outline-none"
              />
            </label>
          ) : null}
          {toolbar}
        </div>
      )}
      <div className={cn("min-h-0 flex-1 overflow-auto", dense ? "max-h-[calc(100vh-19rem)]" : "")}>
        <table className="table-dense">
          <thead>
            {table.getHeaderGroups().map((group) => (
              <tr key={group.id}>
                {group.headers.map((header) => {
                  const canSort = header.column.getCanSort();
                  const sorted = header.column.getIsSorted();
                  return (
                    <th
                      key={header.id}
                      scope="col"
                      className={cn("whitespace-nowrap", header.column.columnDef.meta as string | undefined)}
                      aria-sort={sorted === "asc" ? "ascending" : sorted === "desc" ? "descending" : "none"}
                    >
                      {header.isPlaceholder ? null : (
                        <button
                          type="button"
                          className={cn("inline-flex items-center gap-1", canSort ? "hover:text-ink" : "cursor-default")}
                          onClick={canSort ? header.column.getToggleSortingHandler() : undefined}
                          disabled={!canSort}
                        >
                          {flexRender(header.column.columnDef.header, header.getContext())}
                          {canSort ? (
                            sorted === "asc" ? (
                              <ArrowUp className="size-3" aria-hidden />
                            ) : sorted === "desc" ? (
                              <ArrowDown className="size-3" aria-hidden />
                            ) : (
                              <ChevronsUpDown className="size-3 opacity-50" aria-hidden />
                            )
                          ) : null}
                        </button>
                      )}
                    </th>
                  );
                })}
              </tr>
            ))}
          </thead>
          <tbody>
            {visible.length === 0 ? (
              <tr>
                <td colSpan={columns.length} className="p-0">
                  {empty ?? <p className="px-4 py-10 text-center text-sm text-ink-muted">{t("common.empty")}</p>}
                </td>
              </tr>
            ) : (
              visible.map((row) => (
                <tr
                  key={row.id}
                  {...(rowAttributes ? rowAttributes(row.original) : {})}
                  className={onRowClick ? "cursor-pointer" : undefined}
                  onClick={onRowClick ? () => onRowClick(row.original) : undefined}
                  tabIndex={onRowClick ? 0 : undefined}
                  onKeyDown={
                    onRowClick
                      ? (event) => {
                          if (event.key === "Enter" || event.key === " ") {
                            event.preventDefault();
                            onRowClick(row.original);
                          }
                        }
                      : undefined
                  }
                >
                  {row.getVisibleCells().map((cell) => (
                    <td key={cell.id} className="whitespace-nowrap">
                      {flexRender(cell.column.columnDef.cell, cell.getContext())}
                    </td>
                  ))}
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
      <div className="flex items-center justify-between border-t border-line px-3 py-2 text-xs text-ink-muted">
        <span className="tabular">{`${rows.length} / ${data.length}`}</span>
        {pageCount > 1 ? (
          <span className="flex items-center gap-2">
            <button
              type="button"
              className="btn-ghost btn-sm"
              onClick={() => setPage(current - 1)}
              disabled={current <= 1}
            >
              {t("common.previous")}
            </button>
            <span className="tabular">{t("common.pageOf", { page: current, pages: pageCount })}</span>
            <button
              type="button"
              className="btn-ghost btn-sm"
              onClick={() => setPage(current + 1)}
              disabled={current >= pageCount}
            >
              {t("common.next")}
            </button>
          </span>
        ) : null}
      </div>
    </div>
  );
}
