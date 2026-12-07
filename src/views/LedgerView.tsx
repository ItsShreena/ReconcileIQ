import React, { useState } from 'react';
import { BookOpen, Search } from 'lucide-react';
import type { LedgerEntry, LedgerPaymentStatus, NavSectionId } from '../types/reconciliation';

interface LedgerViewProps {
  entries: LedgerEntry[];
  onNavigate: (section: NavSectionId) => void;
}

export const LedgerView: React.FC<LedgerViewProps> = ({ entries, onNavigate }) => {
  const [query, setQuery] = useState('');
  const [paymentFilter, setPaymentFilter] = useState<'all' | LedgerPaymentStatus>('all');

  const filtered = entries.filter((entry) => {
    if (paymentFilter !== 'all' && entry.payment_status !== paymentFilter) return false;
    if (!query.trim()) return true;
    const q = query.toLowerCase();
    return (
      entry.entry_identifier.toLowerCase().includes(q) ||
      entry.counterparty_name.toLowerCase().includes(q) ||
      (entry.invoice_reference?.toLowerCase().includes(q) ?? false)
    );
  });

  return (
    <div className="space-y-6">
      <div className="rq-toolbar md:flex-row md:items-center md:justify-between">
        <div className="relative flex-1 md:max-w-md">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#A7A69E]" />
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search entry ID, invoice reference, or customer/vendor..."
            aria-label="Search ledger entries"
            className="rq-input-search"
          />
        </div>

        <select
          value={paymentFilter}
          onChange={(e) => setPaymentFilter(e.target.value as 'all' | LedgerPaymentStatus)}
          aria-label="Filter by payment status"
          className="rq-select w-full md:w-48 shrink-0"
        >
          <option value="all">All Payment Statuses</option>
          <option value="open">Open</option>
          <option value="partial">Partial</option>
          <option value="paid">Paid</option>
        </select>
      </div>

      <section className="rq-card overflow-hidden">
        <div className="overflow-x-auto">
          <table className="rq-table">
            <thead className="rq-thead">
              <tr>
                <th className="rq-th">Entry Identifier</th>
                <th className="rq-th">Invoice Reference</th>
                <th className="rq-th">Customer / Vendor</th>
                <th className="rq-th">Transaction Date</th>
                <th className="rq-th text-right">Amount</th>
                <th className="rq-th">Payment Status</th>
              </tr>
            </thead>
            <tbody>
              {filtered.length === 0 ? (
                <tr>
                  <td colSpan={6} className="p-0">
                    <div className="rq-empty-state">
                      <BookOpen className="h-7 w-7 text-[#D6C5A5]/60" />
                      <p className="mt-3 text-sm font-medium text-[#F3EBDD]">
                        No imported ledger records yet
                      </p>
                      <p className="mt-1 max-w-md text-xs text-[#A7A69E] leading-relaxed">
                        ReconcileIQ reconciles exported ledger CSVs without duplicating full bookkeeping software. Upload a ledger CSV via FastAPI to inspect entries here.
                      </p>
                      <button
                        type="button"
                        onClick={() => onNavigate('imports')}
                        className="rq-btn-outline-champagne mt-4"
                      >
                        Open CSV Imports
                      </button>
                    </div>
                  </td>
                </tr>
              ) : (
                filtered.map((entry) => {
                  const isNegative = entry.amount.trim().startsWith('-');
                  return (
                    <tr key={entry.id} className="border-b border-[#D6C5A5]/8 hover:bg-[#2C2D28]/60">
                      <td className="rq-td font-mono text-[#D6C5A5] whitespace-nowrap">
                        <span>{entry.entry_identifier}</span>
                        {entry.occurrence_index > 1 && (
                          <span
                            title={`Repeated entry occurrence #${entry.occurrence_index} (row ${entry.source_row_number})`}
                            className="ml-2 text-[10px] text-[#A7A69E]"
                          >
                            #{entry.occurrence_index}
                          </span>
                        )}
                      </td>
                      <td className="rq-td font-mono text-[#A7A69E] whitespace-nowrap">
                        {entry.invoice_reference || '—'}
                      </td>
                      <td className="rq-td text-[#F3EBDD] max-w-xs truncate">
                        {entry.counterparty_name}
                      </td>
                      <td className="rq-td font-mono tabular-nums text-[#F3EBDD] whitespace-nowrap">
                        {entry.tx_date}
                      </td>
                      <td
                        title={`Original CSV value: ${entry.raw_amount_str} (${entry.direction})`}
                        className={`rq-td font-mono text-right tabular-nums whitespace-nowrap ${
                          isNegative ? 'text-[#B85C52]' : 'text-[#4F8A6B]'
                        }`}
                      >
                        {entry.amount}
                      </td>
                      <td className="rq-td text-[#C79248] capitalize whitespace-nowrap">
                        {entry.payment_status}
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
};
