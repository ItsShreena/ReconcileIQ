import React from 'react';
import { Code2, Menu } from 'lucide-react';
import type { AuthSession } from '../../services/apiClient';
import type { NavSectionId } from '../../types/reconciliation';

const SECTION_META: Record<NavSectionId, { title: string; subtitle: string }> = {
  overview: {
    title: 'Overview',
    subtitle: 'Reconciliation posture, pipeline readiness, and workspace activity',
  },
  reconciliation: {
    title: 'Reconciliation',
    subtitle: 'Confidence-ranked match review queue and evidence inspection',
  },
  transactions: {
    title: 'Transactions',
    subtitle: 'Normalized bank statement lines imported into the workspace',
  },
  ledger: {
    title: 'Ledger',
    subtitle: 'Imported business invoices, bills, and counterparty records',
  },
  imports: {
    title: 'Imports',
    subtitle: 'CSV upload, column mapping preview, validation, and duplicate guard',
  },
  reports: {
    title: 'Reports',
    subtitle: 'Reconciliation summaries, stage yield analytics, and CSV exports',
  },
  'audit-trail': {
    title: 'Audit Trail',
    subtitle: 'Immutable change history across imports, matches, and settings',
  },
  settings: {
    title: 'Settings',
    subtitle: 'Workspace profile, matching tolerances, formats, and security',
  },
};

interface TopHeaderProps {
  activeSection: NavSectionId;
  businessName: string;
  session: AuthSession | null;
  onSwitchWorkspace: (workspaceId: string) => void;
  onOpenMobileNav: () => void;
  onOpenBlueprint: () => void;
}

export const TopHeader: React.FC<TopHeaderProps> = ({
  activeSection,
  businessName,
  session,
  onSwitchWorkspace,
  onOpenMobileNav,
  onOpenBlueprint,
}) => {
  const meta = SECTION_META[activeSection];
  const hasMultipleWorkspaces = Boolean(session && session.workspaces.length > 1);

  return (
    <header className="sticky top-0 z-20 border-b border-[#D6C5A5]/12 bg-[#171817]/95 backdrop-blur-sm px-4 sm:px-6 lg:px-8">
      <div className="rq-app-container flex min-h-[78px] items-center justify-between gap-4 py-3.5">
        <div className="flex items-center gap-3 min-w-0 flex-1">
          <button
            type="button"
            onClick={onOpenMobileNav}
            aria-label="Open navigation menu"
            className="lg:hidden inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-[#D6C5A5]/15 bg-[#242521] text-[#F3EBDD] hover:border-[#D6C5A5]/35 transition-colors"
          >
            <Menu className="h-4 w-4" />
          </button>

          <div className="min-w-0">
            <div className="flex items-center gap-2 text-xs text-[#A7A69E]">
              <span className="truncate">{businessName}</span>
              <span aria-hidden="true">/</span>
              <span className="text-[#D6C5A5] whitespace-nowrap shrink-0">{meta.title}</span>
            </div>
            <h1 className="mt-0.5 font-display text-2xl font-semibold tracking-tight text-[#F3EBDD] leading-tight truncate">
              {meta.title}
            </h1>
          </div>
        </div>

        <div className="flex items-center gap-2.5 shrink-0">
          {hasMultipleWorkspaces && session && (
            <select
              aria-label="Switch active workspace"
              value={session.workspaceId}
              onChange={(e) => onSwitchWorkspace(e.target.value)}
              className="rq-select h-9 max-w-[180px] text-xs"
            >
              {session.workspaces.map((ws) => (
                <option key={ws.workspace_id} value={ws.workspace_id}>
                  {ws.workspace_name} ({ws.role})
                </option>
              ))}
            </select>
          )}

          {session && (
            <span className="hidden sm:inline-flex h-9 items-center rounded-lg border border-[#D6C5A5]/20 bg-[#242521] px-3 font-mono text-[11px] uppercase tracking-wide text-[#D6C5A5] whitespace-nowrap shrink-0">
              Role: {session.role}
            </span>
          )}

          <button
            type="button"
            onClick={onOpenBlueprint}
            className="inline-flex h-9 items-center justify-center gap-2 rounded-lg border border-[#D6C5A5]/30 bg-[#242521] px-3 sm:px-4 text-xs font-medium text-[#D6C5A5] hover:bg-[#2C2D28] hover:border-[#D6C5A5]/50 transition-colors whitespace-nowrap shrink-0"
          >
            <Code2 className="h-3.5 w-3.5 shrink-0" />
            <span>API &amp; Schema Spec</span>
          </button>
        </div>
      </div>
    </header>
  );
};
