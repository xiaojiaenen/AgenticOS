/**
 * 管理后台通用数据表格：TanStack Table + shadcn Table 样式。
 * - 加载态渲染骨架行
 * - 空态渲染传入的 emptyState（默认用统一的 EmptyState）
 * - 列定义支持 enableSorting 开启排序（表头可点击、键盘可达、带 aria-sort）
 * - 分页由外部受控（配合 <Pagination /> 使用）
 *
 * 列元信息（columnDef.meta）支持：
 * - `align: 'right'` —— 单元格右对齐（数字列用）
 * - `numeric: true` —— 等宽数字（tabular-nums），避免刷新时数字左右跳动
 *
 * 注意：本组件只对「当前传入的 data」做客户端排序。配服务端分页时，
 * 排序仅作用于当前页数据，调用方应在 UI 上注明（见各管理页表头说明）。
 */
import * as React from 'react';
import {
  ColumnDef,
  flexRender,
  getCoreRowModel,
  getPaginationRowModel,
  getSortedRowModel,
  PaginationState,
  RowData,
  SortingState,
  useReactTable,
} from '@tanstack/react-table';
import { ChevronDown, ChevronUp } from 'lucide-react';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/shadcn/table';
import { Skeleton } from '@/components/shadcn/skeleton';
import { EmptyState } from '@/components/ui/EmptyState';
import { Pagination } from './Pagination';
import { cn } from '@/lib/utils';

/**
 * 列元信息扩展：数字列声明右对齐 + 等宽数字。
 *
 * 声明式比在每个 cell 里手写 class 好 —— 一列有 10 处用法时，忘一处就会
 * 出现「同一列有的对齐有的不对齐」。
 */
declare module '@tanstack/react-table' {
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  interface ColumnMeta<TData extends RowData, TValue> {
    align?: 'left' | 'right';
    numeric?: boolean;
  }
}

export interface DataTableProps<TData> {
  columns: ColumnDef<TData, unknown>[];
  data: TData[];
  isLoading?: boolean;
  emptyState?: React.ReactNode;
  /** 空态标题，配合 emptyState 一起给 */
  emptyTitle?: string;
  emptyDescription?: string;
  className?: string;
  skeletonRows?: number;
  /**
   * 客户端分页每页条数。传 0 / 不传 = 不分页（服务端分页的页面自己渲染分页器）。
   */
  pageSize?: number;
}

export function DataTable<TData>({
  columns,
  data,
  isLoading = false,
  emptyState,
  emptyTitle = '暂无数据',
  emptyDescription,
  className,
  skeletonRows = 8,
  pageSize = 0,
}: DataTableProps<TData>) {
  const [sorting, setSorting] = React.useState<SortingState>([]);
  const paginated = pageSize > 0;

  // 不分页时给一个足够大的 pageSize：这样只有一套状态，不用两套调用路径
  const [pagination, setPagination] = React.useState<PaginationState>({
    pageIndex: 0,
    pageSize: paginated ? pageSize : 100_000,
  });

  React.useEffect(() => {
    if (!paginated) return;
    setPagination((prev) =>
      prev.pageSize === pageSize ? prev : { pageIndex: 0, pageSize },
    );
  }, [pageSize, paginated]);

  const table = useReactTable({
    data,
    columns,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getPaginationRowModel: getPaginationRowModel(),
    // 数据变化（删除/筛选）后自动回到合法页，避免停在一个空页上
    autoResetPageIndex: true,
    state: { sorting, pagination },
    onSortingChange: setSorting,
    onPaginationChange: setPagination,
  });

  const columnCount = columns.length;

  return (
    <div className={cn('w-full', className)}>
      {/* 首尾列留白由 table.tsx 的 first:pl-5 / last:pr-5 统一提供 */}
      <div className="w-full overflow-x-auto">
        <Table className="border-separate border-spacing-0">
        <TableHeader>
          {table.getHeaderGroups().map((headerGroup) => (
            <TableRow
              key={headerGroup.id}
              className="border-0 bg-transparent hover:bg-transparent"
            >
              {headerGroup.headers.map((header, headerIndex) => {
                const canSort = header.column.getCanSort();
                const sorted = header.column.getIsSorted();
                const meta = header.column.columnDef.meta;
                const align = meta?.align ?? 'left';
                return (
                  <TableHead
                    key={header.id}
                    className={cn(
                      // 表头不去填整块底色：只留一条细底边 + 弱化字重，
                      // 让视线落在数据上而不是表头色块上（Linear / Stripe 的表格都是这个取向）
                      'h-11 whitespace-nowrap border-b border-[var(--border-subtle)] bg-[var(--surface-1)]/55 backdrop-blur-md',
                      'text-[11px] font-medium uppercase tracking-[0.08em] text-[var(--muted-foreground)]',
                      // 首尾列额外内缩，让表格不要贴着卡片边缘
                      headerIndex === 0 && 'pl-5',
                      headerIndex === headerGroup.headers.length - 1 && 'pr-5',
                      !canSort && 'cursor-default',
                      headerIndex !== 0 && headerIndex !== headerGroup.headers.length - 1 && 'px-4',
                      align === 'right' && 'text-right',
                      canSort && 'select-none transition-colors hover:text-[var(--foreground)]',
                    )}
                    // 可访问性（§5.5）：`<th>` **不能**加 role="button" ——
                    // 那会覆盖隐式的 columnheader，读屏拿不到表头与单元格的
                    // 关联；`aria-sort` 挂在 role=button 上也是 axe 的
                    // aria-allowed-attr 违规。交互下沉到内部真实 <button>，
                    // <th> 保持原生语义。
                    aria-sort={
                      sorted === 'asc' ? 'ascending' : sorted === 'desc' ? 'descending' : canSort ? 'none' : undefined
                    }
                  >
                    {canSort ? (
                      <button
                        type="button"
                        onClick={header.column.getToggleSortingHandler()}
                        className={cn(
                          'inline-flex items-center gap-1 rounded-sm',
                          'focus-visible:outline-none focus-visible:ring-2',
                          'focus-visible:ring-[var(--ring)] focus-visible:ring-offset-1',
                          align === 'right' && 'flex-row-reverse',
                        )}
                      >
                        {header.isPlaceholder
                          ? null
                          : flexRender(header.column.columnDef.header, header.getContext())}
                        {/* 排序指示用图标而不是 ↑↓ 字符：字符在表头里跟正文挤在一起，
                            而且读屏会把它念成「上箭头」而不是「升序」。 */}
                        {sorted === 'asc' ? (
                          <ChevronUp size={13} className="text-[var(--foreground)]" aria-hidden />
                        ) : sorted === 'desc' ? (
                          <ChevronDown size={13} className="text-[var(--foreground)]" aria-hidden />
                        ) : null}
                        {sorted ? (
                          <span className="sr-only">
                            {sorted === 'asc' ? '（升序）' : '（降序）'}
                          </span>
                        ) : null}
                      </button>
                    ) : (
                      <span
                        className={cn(
                          'inline-flex items-center gap-1',
                          align === 'right' && 'flex-row-reverse',
                        )}
                      >
                        {header.isPlaceholder
                          ? null
                          : flexRender(header.column.columnDef.header, header.getContext())}
                      </span>
                    )}
                  </TableHead>
                );
              })}
            </TableRow>
          ))}
        </TableHeader>
        <TableBody>
          {isLoading ? (
            Array.from({ length: skeletonRows }).map((_, rowIndex) => (
              <TableRow key={`skeleton-${rowIndex}`}>
                {table.getAllLeafColumns().map((column, colIndex) => (
                  <TableCell key={`${column.id}-${colIndex}`}>
                    <Skeleton className="h-4 w-full max-w-[180px]" />
                  </TableCell>
                ))}
              </TableRow>
            ))
          ) : table.getRowModel().rows.length > 0 ? (
            table.getRowModel().rows.map((row, rowIndex) => (
              <TableRow
                key={row.id}
                // 不用斑马纹：交错底色 + 行入场动画在长表里会变成视觉噪音。
                // 现代数据表（Linear / Stripe）用单一行分隔线 + hover 高亮就已足够。
                style={{ animationDelay: `${Math.min(rowIndex * 18, 220)}ms` }}
                className={cn(
                  'transition-colors duration-150 animate-in fade-in duration-200 fill-mode-both',
                  'hover:bg-[var(--primary)]/[0.045] dark:hover:bg-[var(--primary)]/[0.08]',
                  // 行分隔用 cell 底边，配合 border-separate 保证留白不被压缩
                  '[&>td]:border-b [&>td]:border-[var(--border-subtle)]',
                  'last:[&>td]:border-b-0',
                )}
              >
                {row.getVisibleCells().map((cell) => {
                  const meta = cell.column.columnDef.meta;
                  return (
                    <TableCell
                      key={cell.id}
                      className={cn(
                        meta?.align === 'right' && 'text-right',
                        // 等宽数字：数值变化时字宽不变，不会左右跳动
                        meta?.numeric && 'tabular-nums',
                      )}
                    >
                      {flexRender(cell.column.columnDef.cell, cell.getContext())}
                    </TableCell>
                  );
                })}
              </TableRow>
            ))
          ) : (
            <TableRow className="hover:bg-transparent">
              <TableCell colSpan={columnCount} className="p-0">
                {emptyState ?? (
                  <EmptyState size="compact" title={emptyTitle} description={emptyDescription} />
                )}
              </TableCell>
            </TableRow>
          )}
        </TableBody>
      </Table>
      </div>

      {paginated && !isLoading && table.getRowModel().rows.length > 0 ? (
        <div className="px-5">
          <Pagination
            currentPage={table.getState().pagination.pageIndex + 1}
            totalPages={table.getPageCount()}
            onPageChange={(page) => table.setPageIndex(page - 1)}
            totalLabel={`共 ${data.length} 条`}
            pageSize={pageSize}
            onPageSizeChange={(size) => table.setPageSize(size)}
            dense
          />
        </div>
      ) : null}
    </div>
  );
}
