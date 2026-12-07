import React, { useState } from 'react';
import { ArrowLeftRight, Search } from 'lucide-react';
import type { BankLine, BankLineStatus, NavSectionId, TransactionDirection } from '../types/reconciliation';

interface TransactionsViewProps {
  transactions: BankLine[];
  onNavigate: (section: NavSectionId) => void;
}

export const TransactionsView: React.FC<TransactionsViewProps> = ({
  transactions,
  onNavigate,
}) => {
  const [query, setQuery] = useState('');
  const [directionFilter, setDirectionFilter] = useState<'all' | TransactionDirection>('all');
  const [statusFilter, setStatusFilter] = useState<'all' | BankLineStatus>('all');

  const filtered = transactions.filter((tx) => {
    if (directionFilter !== 'all' && tx.direction !== directionFilter) return false;
    if (statusFilter !== 'all' && tx.reconciliation_status !== statusFilter) return false;
    if (!query.trim()) return true;
    const q = query.toLowerCase();
    return (
      tx.description_raw.toLowerCase().includes(q) ||
      (tx.reference_number?.toLowerCase().includes(q) ?? false) ||
      (tx.external_tx_id?.toLowerCase().includes(q) ?? false)
    );
  });

  return (
    <div className="space-y-6">
      {/* Search & Filters */}
      <div className="rq-toolbar md:flex-row md:items-center md:justify-between">
        <div className="relative flex-1 md:max-w-md">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#A7A69E]" />
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search description, reference number, or transaction ID..."
            aria-label="Search bank transactions"
            className="rq-input-search"
          />
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 md:flex md:items-center gap-3 shrink-0">
          <select
            value={directionFilter}
            onChange={(e) => setDirectionFilter(e.target.value as 'all' | TransactionDirection)}
            aria-label="Filter by credit or debit"
            className="rq-select w-full md:w-40"
          >
            <option value="all">All Directions</option>
            <option value="credit">Credit</option>
            <option value="debit">Debit</option>
          </select>

          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value as 'all' | BankLineStatus)}
            aria-label="Filter by reconciliation status"
            className="rq-select w-full md:w-44"
          >
            <option value="all">All Statuses</option>
            <option value="unmatched">Unmatched</option>
            <option value="auto_matched">Auto-Matched</option>
            <option value="needs_review">Needs Review</option>
            <option value="ai_suggested">AI Suggested</option>
            <option value="confirmed">Confirmed</option>
            <option value="rejected">Rejected</option>
          </select>
        </div>
      </div>

      {/* Financial Table */}
      <section className="rq-card overflow-hidden">
        <div className="overflow-x-auto">
          <table className="rq-table">
            <thead className="rq-thead">
              <tr>
                <th className="rq-th">Transaction ID</th>
                <th className="rq-th">Date</th>
                <th className="rq-th">Description</th>
                <th className="rq-th text-right">Amount</th>
                <th className="rq-th">Credit / Debit</th>
                <th className="rq-th">Reference Number</th>
                <th className="rq-th">Status</th>
              </tr>
            </thead>
            <tbody>
              {filtered.length === 0 ? (
                <tr>
                  <td colSpan={7} className="p-0">
                    <div className="rq-empty-state">
                      <ArrowLeftRight className="h-7 w-7 text-[#D6C5A5]/60" />
                      <p className="mt-3 text-sm font-medium text-[#F3EBDD]">
                        No bank statement transactions loaded
                      </p>
                      <p className="mt-1 max-w-md text-xs text-[#A7A69E] leading-relaxed">
                        Normalized rows from <span className="font-mono">bank_lines</span> will populate here once a bank statement CSV is ingested via FastAPI.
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
                filtered.map((tx) => {
                  const isNegative = tx.amount.trim().startsWith('-');
                  return (
                    <tr key={tx.id} className="border-b border-[#D6C5A5]/8 hover:bg-[#2C2D28]/60">
                      <td className="rq-td font-mono text-[#D6C5A5] whitespace-nowrap">
                        <span>{tx.external_tx_id || tx.id.slice(0, 8)}</span>
                        {tx.occurrence_index > 1 && (
                          <span
                            title={`Repeated transaction occurrence #${tx.occurrence_index} (row ${tx.source_row_number})`}
                            className="ml-2 text-[10px] text-[#A7A69E]"
                          >
                            #{tx.occurrence_index}
                          </span>
                        )}
                      </td>
                      <td className="rq-td font-mono tabular-nums text-[#F3EBDD] whitespace-nowrap">
                        {tx.tx_date}
                      </td>
                      <td className="rq-td text-[#F3EBDD] max-w-xs truncate">
                        {tx.description_raw}
                      </td>
                      <td
                        title={`Original CSV value: ${tx.raw_amount_str}`}
                        className={`rq-td font-mono text-right tabular-nums whitespace-nowrap ${
                          isNegative ? 'text-[#B85C52]' : 'text-[#4F8A6B]'
                        }`}
                      >
                        {tx.amount}
                      </td>
                      <td className="rq-td text-[#A7A69E] capitalize whitespace-nowrap">
                        {tx.direction}
                      </td>
                      <td className="rq-td font-mono text-[#A7A69E] whitespace-nowrap">
                        {tx.reference_number || '—'}
                      </td>
                      <td className="rq-td text-[#C79248] whitespace-nowrap">
                        {tx.reconciliation_status}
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
