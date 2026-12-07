import React, { useState } from 'react';
import { X } from 'lucide-react';
import {
  API_ENDPOINTS_SPEC,
  DATABASE_SCHEMA_SPEC,
  PHASE_ROADMAP,
} from '../data/architectureSpec';
import { getBuildMetadata } from '../services/apiClient';

interface BlueprintModalProps {
  open: boolean;
  onClose: () => void;
}

type BlueprintTab = 'schema' | 'api' | 'boundaries';

export const BlueprintModal: React.FC<BlueprintModalProps> = ({ open, onClose }) => {
  const [activeTab, setActiveTab] = useState<BlueprintTab>('schema');
  const buildMeta = getBuildMetadata();

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="blueprint-modal-title"
    >
      <div className="flex max-h-[88vh] w-full max-w-5xl flex-col overflow-hidden rounded-xl border border-[#D6C5A5]/20 bg-[#1B1C1A] shadow-2xl">
        {/* Header */}
        <div className="flex items-start justify-between gap-4 border-b border-[#D6C5A5]/12 px-5 py-4 sm:items-center sm:px-6">
          <div className="min-w-0">
            <h2
              id="blueprint-modal-title"
              className="font-display text-2xl font-semibold text-[#F3EBDD] leading-tight"
            >
              ReconcileIQ Technical Architecture
            </h2>
            <p className="mt-1 text-xs text-[#A7A69E]">
              FastAPI, SQLAlchemy 2.0 PostgreSQL, Celery, Local Storage, and Self-Hosted Container Contracts · Build{' '}
              <span className="font-mono text-[#D6C5A5]">
                v{buildMeta.version}
                {buildMeta.gitSha !== 'unknown' ? ` (${buildMeta.gitSha.slice(0, 8)})` : ''}
              </span>
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close specification modal"
            className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-[#D6C5A5]/15 bg-[#242521] text-[#A7A69E] hover:text-[#F3EBDD] transition-colors"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Segmented Tabs */}
        <div className="flex items-center gap-2 overflow-x-auto border-b border-[#D6C5A5]/10 bg-[#171817] px-5 py-3 sm:px-6">
          {(
            [
              { id: 'schema', label: `PostgreSQL Schema (${DATABASE_SCHEMA_SPEC.length} Tables)` },
              { id: 'api', label: `FastAPI REST Contracts (${API_ENDPOINTS_SPEC.length} Endpoints)` },
              { id: 'boundaries', label: 'Runtime Boundaries & Architecture' },
            ] as const
          ).map((tab) => (
            <button
              key={tab.id}
              type="button"
              onClick={() => setActiveTab(tab.id)}
              className={`inline-flex h-9 shrink-0 items-center rounded-md px-3.5 text-xs font-medium transition-colors whitespace-nowrap ${
                activeTab === tab.id
                  ? 'bg-[#D6C5A5] text-[#171817]'
                  : 'bg-[#242521] text-[#A7A69E] hover:text-[#F3EBDD]'
              }`}
            >
              {tab.label}
            </button>
          ))}
        </div>

        {/* Content */}
        <div className="flex-1 overflow-y-auto p-5 sm:p-6 space-y-6">
          {activeTab === 'schema' && (
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              {DATABASE_SCHEMA_SPEC.map((table) => (
                <div
                  key={table.name}
                  className="flex flex-col rounded-lg border border-[#D6C5A5]/12 bg-[#242521] p-4 sm:p-5"
                >
                  <div className="flex items-baseline justify-between gap-3">
                    <h3 className="font-mono text-sm font-medium text-[#D6C5A5]">{table.name}</h3>
                    <span className="text-xs text-[#A7A69E] tabular-nums shrink-0">
                      {table.columns.length} cols
                    </span>
                  </div>
                  <p className="mt-1 text-xs text-[#A7A69E]">{table.purpose}</p>
                  <div className="mt-3 flex-1 divide-y divide-[#D6C5A5]/8 border-t border-[#D6C5A5]/10">
                    {table.columns.map((col) => (
                      <div
                        key={col.name}
                        className="flex items-center justify-between gap-3 py-1.5 text-xs"
                      >
                        <span className="font-mono text-[#F3EBDD]">{col.name}</span>
                        <span className="font-mono text-[#A7A69E] truncate text-right">{col.type}</span>
                      </div>
                    ))}
                  </div>
                  <div className="mt-3 border-t border-[#D6C5A5]/10 pt-2.5 space-y-0.5">
                    {table.indexesAndConstraints.map((idx) => (
                      <div key={idx} className="font-mono text-[11px] text-[#C79248] break-words">
                        {idx}
                      </div>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}

          {activeTab === 'api' && (
            <div className="overflow-x-auto rounded-lg border border-[#D6C5A5]/12 bg-[#242521]">
              <table className="rq-table">
                <thead className="rq-thead">
                  <tr>
                    <th className="rq-th">Method</th>
                    <th className="rq-th">Endpoint</th>
                    <th className="rq-th">Phase</th>
                    <th className="rq-th">Status</th>
                    <th className="rq-th">Contract Summary</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#D6C5A5]/8">
                  {API_ENDPOINTS_SPEC.map((ep) => (
                    <tr key={`${ep.method}-${ep.path}`} className="hover:bg-[#2C2D28]/60">
                      <td className="px-4 py-2.5 font-mono font-medium text-[#D6C5A5] whitespace-nowrap">
                        {ep.method}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-[#F3EBDD] whitespace-nowrap">{ep.path}</td>
                      <td className="px-4 py-2.5 text-[#A7A69E] whitespace-nowrap">{ep.phase}</td>
                      <td className="px-4 py-2.5 text-[#4F8A6B] whitespace-nowrap">
                        {ep.status === 'implemented'
                          ? 'Implemented (Code)'
                          : 'Internal Only (Docker Net)'}
                      </td>
                      <td className="px-4 py-2.5 text-[#A7A69E] min-w-[240px]">{ep.summary}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {activeTab === 'boundaries' && (
            <div className="space-y-6">
              <div className="rounded-lg border border-[#A45F3C]/35 bg-[#242521] p-5">
                <h3 className="text-sm font-semibold text-[#F3EBDD]">
                  Zero-Cost Self-Hosted Architecture &amp; Sandbox Boundary
                </h3>
                <ul className="mt-3 space-y-2 text-xs text-[#A7A69E] leading-relaxed">
                  <li>
                    <strong className="text-[#F3EBDD]">Sandbox Preview Mode:</strong> When{' '}
                    <span className="font-mono">VITE_API_BASE_URL</span> is unset, the React SPA
                    renders cleanly without requiring live PostgreSQL, Redis, Celery, or JWT secrets.
                  </li>
                  <li>
                    <strong className="text-[#F3EBDD]">Self-Hosted Docker Compose Stack:</strong>{' '}
                    Backend API, Celery workers, PostgreSQL 16, Redis 7, local CSV volume storage,
                    and optional Prometheus/Grafana monitoring run locally via{' '}
                    <span className="font-mono">infrastructure/docker-compose.yml</span> after
                    configuring <span className="font-mono">.env</span> from{' '}
                    <span className="font-mono">.env.example</span>.
                  </li>
                  <li>
                    <strong className="text-[#F3EBDD]">Fail-Closed Security Guarantees:</strong>{' '}
                    No SQLite, browser <span className="font-mono">localStorage</span> token storage,
                    or simulated backend persistence are used in production paths.
                  </li>
                </ul>
              </div>

              <div className="space-y-2">
                <h3 className="text-sm font-semibold text-[#F3EBDD]">
                  8-Phase Architecture Coverage
                </h3>
                <div className="divide-y divide-[#D6C5A5]/10 rounded-lg border border-[#D6C5A5]/12 bg-[#242521]">
                  {PHASE_ROADMAP.map((item) => (
                    <div
                      key={item.phase}
                      className="flex flex-col gap-1 px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
                    >
                      <div>
                        <span className="font-mono text-xs text-[#D6C5A5]">{item.phase}</span>
                        <span className="mx-2 text-[#A7A69E]">·</span>
                        <span className="text-sm font-medium text-[#F3EBDD]">{item.title}</span>
                        <p className="mt-0.5 text-xs text-[#A7A69E]">{item.summary}</p>
                      </div>
                      <span
                        className={`font-mono text-xs shrink-0 ${
                          item.status === 'implemented' ? 'text-[#4F8A6B]' : 'text-[#A7A69E]'
                        }`}
                      >
                        {item.status === 'implemented' ? 'Implemented (Code)' : 'Planned'}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
