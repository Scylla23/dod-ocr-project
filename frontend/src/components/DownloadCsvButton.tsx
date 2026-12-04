import { downloadCsv, toCsv } from "../csv";
import { useApp } from "../store";

export function DownloadCsvButton() {
  const session = useApp((s) => s.session);
  if (!session) return null;

  const disabled = session.extraction_errors.length > 0 && !Object.values(session.values)
    .some((value) => typeof value === "string" ? value.trim() : value.some((item) => item.trim()));

  function handleClick() {
    if (!session) return;
    const csv = toCsv(session.schema, session.values, session.confidences);
    const sid = session.session_id.slice(0, 8);
    downloadCsv(`extraction-${sid}.csv`, csv);
  }

  return (
    <button className="link" onClick={handleClick} disabled={disabled}>
      Download CSV
    </button>
  );
}
