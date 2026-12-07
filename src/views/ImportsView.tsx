import React, { useRef, useState } from 'react';
import { CheckCircle2, Download, FileSpreadsheet, Lock, ShieldAlert, UploadCloud } from 'lucide-react';
import { apiClient } from '../services/apiClient';
import { canRoleExportReportCsv, triggerBlobDownload } from '../services/reportingViewModel';
import type {
  ClientCsvPreview,
  ImportRecord,
  ImportSourceType,
  WorkspaceRole,
} from '../types/reconciliation';

interface ImportsViewProps {
  imports: ImportRecord[];
  userRole?: WorkspaceRole | null;
  onImportSuccess: (record: ImportRecord) => void;
}

const TARGET_FIELDS: Record<ImportSourceType, { key: string; label: string; required: boolean }[]> = {
  bank_statement: [
    { key: 'tx_date', label: 'Transaction Date', required: true },
    { key: 'description', label: 'Description / Memo', required: true },
    { key: 'amount', label: 'Signed Amount (or use Debit + Credit)', required: false },
    { key: 'debit_amount', label: 'Debit Amount Column (Optional)', required: false },
    { key: 'credit_amount', label: 'Credit Amount Column (Optional)', required: false },
    { key: 'direction', label: 'Credit / Debit Indicator', required: false },
    { key: 'reference_number', label: 'Reference Number', required: false },
    { key: 'external_tx_id', label: 'External Transaction ID', required: false },
    { key: 'account_identifier', label: 'Account / Source Stream', required: false },
  ],
  ledger: [
    { key: 'entry_identifier', label: 'Entry Identifier', required: true },
    { key: 'tx_date', label: 'Transaction Date', required: true },
    { key: 'counterparty_name', label: 'Customer / Vendor', required: true },
    { key: 'amount', label: 'Signed Amount (or use Debit + Credit)', required: false },
    { key: 'debit_amount', label: 'Debit Amount Column (Optional)', required: false },
    { key: 'credit_amount', label: 'Credit Amount Column (Optional)', required: false },
    { key: 'invoice_reference', label: 'Invoice Reference', required: false },
    { key: 'direction', label: 'Credit / Debit Indicator', required: false },
    { key: 'payment_status', label: 'Payment Status', required: false },
    { key: 'account_identifier', label: 'Account / Ledger Book', required: false },
  ],
};

function computeAutoMapping(headers: string[], sourceType: ImportSourceType): Record<string, string> {
  const heuristics: Record<ImportSourceType, Record<string, string[]>> = {
    bank_statement: {
      tx_date: ['date', 'txdate', 'transactiondate', 'posteddate'],
      description: ['description', 'memo', 'narrative', 'details', 'payee'],
      amount: ['amount', 'value', 'txamount'],
      debit_amount: ['debit', 'debitamount', 'withdrawal', 'dr'],
      credit_amount: ['credit', 'creditamount', 'deposit', 'cr'],
      direction: ['direction', 'type', 'creditdebit', 'drcr'],
      reference_number: ['reference', 'ref', 'referencenumber', 'checkno'],
      external_tx_id: ['id', 'txid', 'transactionid', 'externalid'],
      account_identifier: ['account', 'accountid', 'accountnumber', 'accountname', 'bankaccount', 'sourceaccount'],
    },
    ledger: {
      entry_identifier: ['entryid', 'entryidentifier', 'id', 'recordid'],
      tx_date: ['date', 'txdate', 'invoicedate', 'billdate'],
      counterparty_name: ['counterparty', 'customer', 'vendor', 'name', 'party'],
      amount: ['amount', 'total', 'invoiceamount'],
      debit_amount: ['debit', 'debitamount'],
      credit_amount: ['credit', 'creditamount'],
      invoice_reference: ['invoice', 'invoiceref', 'invoicereference', 'ref'],
      direction: ['direction', 'type', 'creditdebit'],
      payment_status: ['status', 'paymentstatus'],
      account_identifier: ['account', 'accountid', 'ledgerbook', 'sourcestream'],
    },
  };

  const normalizedHeaders = headers.map((h) => ({
    raw: h,
    clean: h.toLowerCase().replace(/[^a-z0-9]/g, ''),
  }));

  const mapping: Record<string, string> = {};
  TARGET_FIELDS[sourceType].forEach((field) => {
    const candidates = heuristics[sourceType][field.key] ?? [field.key.replace(/_/g, '')];
    const exact = normalizedHeaders.find((h) => candidates.includes(h.clean));
    if (exact) {
      mapping[field.key] = exact.raw;
      return;
    }
    const longCandidates = candidates.filter((c) => c.length >= 4);
    const partial = normalizedHeaders.find((h) => longCandidates.some((c) => h.clean.includes(c)));
    if (partial) {
      mapping[field.key] = partial.raw;
    }
  });
  return mapping;
}

function parseCsvLine(line: string): string[] {
  const result: string[] = [];
  let current = '';
  let inQuotes = false;

  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i];
    if (ch === '"') {
      if (inQuotes && line[i + 1] === '"') {
        current += '"';
        i += 1;
      } else {
        inQuotes = !inQuotes;
      }
    } else if (ch === ',' && !inQuotes) {
      result.push(current.trim());
      current = '';
    } else {
      current += ch;
    }
  }
  result.push(current.trim());
  return result;
}

export const ImportsView: React.FC<ImportsViewProps> = ({
  imports,
  userRole = null,
  onImportSuccess,
}) => {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [sourceType, setSourceType] = useState<ImportSourceType>('bank_statement');
  const [sourceStream, setSourceStream] = useState('');
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<ClientCsvPreview | null>(null);
  const [columnMapping, setColumnMapping] = useState<Record<string, string>>({});
  const [parseError, setParseError] = useState<string | null>(null);
  const [submitState, setSubmitState] = useState<{
    type: 'success' | 'error' | 'info';
    message: string;
  } | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const [downloadState, setDownloadState] = useState<{
    type: 'success' | 'error' | 'info';
    message: string;
  } | null>(null);

  const canDownloadImport = userRole === null || canRoleExportReportCsv(userRole);

  const handleFileSelected = (file: File | null) => {
    setParseError(null);
    setSubmitState(null);
    setSelectedFile(file);
    if (!file) {
      setPreview(null);
      return;
    }

    if (!file.name.toLowerCase().endsWith('.csv')) {
      setParseError('Only .csv files are accepted for reconciliation ingestion.');
      return;
    }

    if (file.size > 10 * 1024 * 1024) {
      setParseError('File exceeds the 10 MB CSV safety limit.');
      return;
    }

    const reader = new FileReader();
    reader.onload = () => {
      const text = typeof reader.result === 'string' ? reader.result : '';
      const lines = text
        .split(/\r?\n/)
        .map((l) => l.trim())
        .filter(Boolean);

      if (lines.length < 2) {
        setParseError('CSV must contain a header row and at least one data row.');
        return;
      }

      const headers = parseCsvLine(lines[0]).filter(Boolean);
      if (headers.length === 0) {
        setParseError('Could not detect valid CSV headers.');
        return;
      }

      const sampleLines = lines.slice(1, 6);
      const sampleRows = sampleLines.map((line) => {
        const cells = parseCsvLine(line);
        const rowObj: Record<string, string> = {};
        headers.forEach((h, idx) => {
          rowObj[h] = cells[idx] ?? '';
        });
        return rowObj;
      });

      setColumnMapping(computeAutoMapping(headers, sourceType));
      setPreview({
        filename: file.name,
        fileSizeBytes: file.size,
        headers,
        sampleRows,
        totalPreviewedRows: lines.length - 1,
      });
    };
    reader.onerror = () => {
      setParseError('Unable to read the selected CSV file.');
    };
    reader.readAsText(file);
  };

  const handleSubmitImport = async () => {
    setSubmitState(null);
    if (!selectedFile) return;

    const missingLabels = TARGET_FIELDS[sourceType]
      .filter((f) => f.required && !columnMapping[f.key])
      .map((f) => f.label);

    const hasAmountMapping =
      Boolean(columnMapping.amount) ||
      (Boolean(columnMapping.debit_amount) && Boolean(columnMapping.credit_amount));
    if (!hasAmountMapping) {
      missingLabels.push('Signed Amount (or both Debit Amount and Credit Amount)');
    }

    if (missingLabels.length > 0) {
      setSubmitState({
        type: 'error',
        message: `Required columns unmapped: ${missingLabels.join(', ')}.`,
      });
      return;
    }

    setSubmitting(true);
    try {
      const created = await apiClient.createImport(
        sourceType,
        columnMapping,
        selectedFile,
        sourceStream
      );
      onImportSuccess(created);
      setSubmitState({
        type: 'success',
        message: `Imported ${created.row_count} rows (${created.duplicate_rows_skipped} cross-file duplicates skipped) · SHA-256 ${created.file_sha256.slice(0, 12)}...`,
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Import request failed.';
      setSubmitState({
        type: apiClient.isLiveConfigured ? 'error' : 'info',
        message: msg,
      });
    } finally {
      setSubmitting(false);
    }
  };

  const handleDownloadImport = async (imp: ImportRecord) => {
    setDownloadState(null);
    if (!canDownloadImport) {
      setDownloadState({
        type: 'info',
        message: 'Viewer role cannot download raw archived CSV files.',
      });
      return;
    }
    setDownloadingId(imp.id);
    try {
      const result = await apiClient.downloadImportCsv(imp.id, imp.filename);
      const started = triggerBlobDownload(result.blob, result.filename);
      setDownloadState({
        type: 'success',
        message: started
          ? `Downloaded archived CSV '${result.filename}'.`
          : `Prepared archived CSV '${result.filename}' (${result.blob.size} bytes).`,
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Unable to download raw CSV import.';
      setDownloadState({
        type: apiClient.isLiveConfigured ? 'error' : 'info',
        message: msg,
      });
    } finally {
      setDownloadingId(null);
    }
  };

  const fields = TARGET_FIELDS[sourceType];

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-1 gap-6 xl:grid-cols-12 xl:items-stretch">
        <section className="xl:col-span-5 rq-card-pad space-y-5">
          <div className="border-b border-[#D6C5A5]/10 pb-4">
            <h2 className="font-display text-xl font-semibold text-[#F3EBDD]">
              CSV Ingestion &amp; Validation
            </h2>
            <p className="mt-1 text-xs text-[#A7A69E]">
              Preview columns locally and submit to FastAPI <span className="font-mono">POST /api/v1/imports</span> when connected to PostgreSQL.
            </p>
          </div>

          <div>
            <div className="text-xs font-medium text-[#A7A69E] mb-2">Import Source Type</div>
            <div className="grid grid-cols-2 gap-1.5 rounded-lg bg-[#171817] p-1">
              {(
                [
                  { id: 'bank_statement', label: 'Bank Statement CSV' },
                  { id: 'ledger', label: 'Ledger CSV' },
                ] as const
              ).map((option) => (
                <button
                  key={option.id}
                  type="button"
                  onClick={() => {
                    setSourceType(option.id);
                    setColumnMapping(preview ? computeAutoMapping(preview.headers, option.id) : {});
                    setSubmitState(null);
                  }}
                  className={`inline-flex h-9 items-center justify-center rounded-md px-3 text-xs font-medium transition-colors whitespace-nowrap ${
                    sourceType === option.id
                      ? 'bg-[#D6C5A5] text-[#171817]'
                      : 'text-[#A7A69E] hover:text-[#F3EBDD]'
                  }`}
                >
                  {option.label}
                </button>
              ))}
            </div>
          </div>

          <div>
            <label htmlFor="source-stream-input" className="block text-xs font-medium text-[#A7A69E] mb-1.5">
              Account / Source Stream Label (Optional)
            </label>
            <input
              id="source-stream-input"
              type="text"
              value={sourceStream}
              onChange={(e) => setSourceStream(e.target.value)}
              placeholder="e.g. Chase Checking ****1001 or Amex ****4002"
              maxLength={128}
              className="rq-input"
            />
          </div>

          <div className="rounded-lg border border-dashed border-[#D6C5A5]/30 bg-[#171817] p-6 text-center">
            <UploadCloud className="mx-auto h-7 w-7 text-[#D6C5A5]" />
            <p className="mt-2.5 text-sm font-medium text-[#F3EBDD]">
              Select a {sourceType === 'bank_statement' ? 'bank statement' : 'ledger'} CSV file
            </p>
            <p className="mt-1 text-xs text-[#A7A69E]">UTF-8 CSV · Maximum 10 MB</p>
            <input
              ref={fileInputRef}
              type="file"
              accept=".csv,text/csv"
              onChange={(e) => handleFileSelected(e.target.files?.[0] ?? null)}
              className="hidden"
            />
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              className="rq-btn-outline-champagne mt-4"
            >
              Choose CSV File
            </button>
          </div>

          {parseError && (
            <div className="flex items-start gap-2.5 rounded-lg border border-[#B85C52]/40 bg-[#171817] p-3 text-xs text-[#B85C52] leading-relaxed">
              <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
              <span className="min-w-0 break-words">{parseError}</span>
            </div>
          )}

          {preview && (
            <div className="space-y-4 border-t border-[#D6C5A5]/10 pt-4">
              <div className="flex items-baseline justify-between gap-3 text-xs">
                <span className="font-mono text-[#F3EBDD] truncate">{preview.filename}</span>
                <span className="font-mono text-[#A7A69E] tabular-nums shrink-0">
                  {preview.totalPreviewedRows} rows
                </span>
              </div>

              <div className="space-y-3">
                {fields.map((field) => (
                  <div
                    key={field.key}
                    className="grid grid-cols-1 gap-1.5 sm:grid-cols-12 sm:items-center sm:gap-3"
                  >
                    <label
                      htmlFor={`map-${field.key}`}
                      className="sm:col-span-5 text-xs text-[#A7A69E]"
                    >
                      {field.label}
                      {field.required && <span className="text-[#C79248]"> *</span>}
                    </label>
                    <select
                      id={`map-${field.key}`}
                      value={columnMapping[field.key] ?? ''}
                      onChange={(e) =>
                        setColumnMapping((prev) => ({ ...prev, [field.key]: e.target.value }))
                      }
                      className="sm:col-span-7 h-9 w-full rounded-lg border border-[#D6C5A5]/15 bg-[#171817] px-3 text-xs text-[#F3EBDD] focus:border-[#D6C5A5] focus:outline-none transition-colors"
                    >
                      <option value="">-- Unmapped --</option>
                      {preview.headers.map((header) => (
                        <option key={header} value={header}>
                          {header}
                        </option>
                      ))}
                    </select>
                  </div>
                ))}
              </div>

              <button
                type="button"
                disabled={submitting}
                onClick={handleSubmitImport}
                className="rq-btn-primary w-full"
              >
                {submitting ? 'Submitting to FastAPI...' : 'Ingest CSV via API'}
              </button>

              {submitState && (
                <div
                  className={`flex items-start gap-2.5 rounded-lg border bg-[#171817] p-3 text-xs leading-relaxed ${
                    submitState.type === 'success'
                      ? 'border-[#4F8A6B]/45 text-[#4F8A6B]'
                      : submitState.type === 'error'
                        ? 'border-[#B85C52]/45 text-[#B85C52]'
                        : 'border-[#D6C5A5]/25 text-[#D6C5A5]'
                  }`}
                >
                  {submitState.type === 'error' ? (
                    <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
                  ) : (
                    <CheckCircle2 className="h-4 w-4 shrink-0 mt-0.5" />
                  )}
                  <span className="min-w-0 break-words">{submitState.message}</span>
                </div>
              )}
            </div>
          )}
        </section>

        <section className="xl:col-span-7 rq-card-pad flex flex-col">
          <div className="flex items-start justify-between gap-4 border-b border-[#D6C5A5]/10 pb-4">
            <div className="min-w-0">
              <h2 className="font-display text-xl font-semibold text-[#F3EBDD]">
                File Preview &amp; Normalization Staging
              </h2>
              <p className="mt-1 text-xs text-[#A7A69E]">
                First 5 rows parsed locally before server-side Decimal &amp; date validation
              </p>
            </div>
            <FileSpreadsheet className="h-5 w-5 text-[#D6C5A5] shrink-0 mt-0.5" />
          </div>

          {!preview ? (
            <div className="flex-1 flex flex-col items-center justify-center py-16 px-4 text-center">
              <FileSpreadsheet className="h-7 w-7 text-[#D6C5A5]/45" />
              <p className="mt-3 text-sm font-medium text-[#F3EBDD]">No CSV file staged</p>
              <p className="mt-1 max-w-md text-xs text-[#A7A69E] leading-relaxed">
                Select any local CSV file on the left to inspect headers and prepare column mapping.
              </p>
            </div>
          ) : (
            <div className="mt-5 overflow-x-auto rounded-lg border border-[#D6C5A5]/12 bg-[#171817]">
              <table className="rq-table">
                <thead className="rq-thead">
                  <tr>
                    {preview.headers.map((h) => (
                      <th key={h} className="px-3.5 py-2.5 font-mono font-medium whitespace-nowrap">
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#D6C5A5]/8">
                  {preview.sampleRows.map((row, idx) => (
                    <tr key={idx} className="hover:bg-[#242521]/60">
                      {preview.headers.map((h) => (
                        <td
                          key={h}
                          className="px-3.5 py-2.5 font-mono text-[#F3EBDD] whitespace-nowrap"
                        >
                          {row[h] || '—'}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>

      <section className="rq-card overflow-hidden">
        <div className="border-b border-[#D6C5A5]/12 px-5 py-4 sm:px-6">
          <h2 className="font-display text-xl font-semibold text-[#F3EBDD]">Import History</h2>
          <p className="mt-0.5 text-xs text-[#A7A69E]">
            SHA-256 file digests prevent duplicate statement or ledger uploads
          </p>
        </div>
        {downloadState && (
          <div
            className={`mx-5 mt-4 flex items-start gap-2.5 rounded-lg border bg-[#171817] p-3 text-xs leading-relaxed sm:mx-6 ${
              downloadState.type === 'success'
                ? 'border-[#4F8A6B]/45 text-[#4F8A6B]'
                : downloadState.type === 'error'
                  ? 'border-[#B85C52]/45 text-[#B85C52]'
                  : 'border-[#D6C5A5]/25 text-[#D6C5A5]'
            }`}
          >
            {downloadState.type === 'error' ? (
              <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
            ) : (
              <CheckCircle2 className="h-4 w-4 shrink-0 mt-0.5" />
            )}
            <span className="min-w-0 break-words">{downloadState.message}</span>
          </div>
        )}
        <div className="overflow-x-auto">
          <table className="rq-table">
            <thead className="rq-thead">
              <tr>
                <th className="rq-th">Filename</th>
                <th className="rq-th">Source Type</th>
                <th className="rq-th">SHA-256 Digest</th>
                <th className="rq-th text-right">Rows</th>
                <th className="rq-th">Status</th>
                <th className="rq-th">Imported At</th>
                <th className="rq-th text-right">Raw CSV</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#D6C5A5]/8">
              {imports.length === 0 ? (
                <tr>
                  <td colSpan={7} className="p-0">
                    <div className="px-6 py-12 text-center text-xs text-[#A7A69E]">
                      No persisted imports returned.{' '}
                      {apiClient.isLiveConfigured
                        ? 'Sign in under Settings and upload a CSV file above.'
                        : 'FastAPI + PostgreSQL ingestion is not configured in this sandbox preview.'}
                    </div>
                  </td>
                </tr>
              ) : (
                imports.map((imp) => (
                  <tr key={imp.id} className="hover:bg-[#2C2D28]/60">
                    <td className="rq-td font-mono text-[#F3EBDD] whitespace-nowrap">
                      {imp.filename}
                    </td>
                    <td className="rq-td text-[#A7A69E] whitespace-nowrap">{imp.source_type}</td>
                    <td className="rq-td font-mono text-[#D6C5A5] whitespace-nowrap">
                      {imp.file_sha256.slice(0, 14)}...
                    </td>
                    <td className="rq-td font-mono text-right tabular-nums text-[#F3EBDD] whitespace-nowrap">
                      {imp.row_count}
                    </td>
                    <td className="rq-td text-[#4F8A6B] whitespace-nowrap">{imp.status}</td>
                    <td className="rq-td font-mono tabular-nums text-[#A7A69E] whitespace-nowrap">
                      {imp.created_at}
                    </td>
                    <td className="rq-td text-right whitespace-nowrap">
                      {canDownloadImport ? (
                        <button
                          type="button"
                          disabled={downloadingId === imp.id}
                          onClick={() => void handleDownloadImport(imp)}
                          className="inline-flex items-center gap-1.5 rounded border border-[#D6C5A5]/25 px-2.5 py-1 text-[11px] text-[#D6C5A5] hover:border-[#D6C5A5]/60 disabled:opacity-50"
                        >
                          <Download className="h-3 w-3" />
                          <span>{downloadingId === imp.id ? 'Downloading...' : 'Download'}</span>
                        </button>
                      ) : (
                        <span className="inline-flex items-center gap-1 text-[11px] text-[#A7A69E]">
                          <Lock className="h-3 w-3 text-[#D6C5A5]/70" />
                          <span>Restricted</span>
                        </span>
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
};
