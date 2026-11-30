import type { Opportunity } from "./api";

function toIcsUtc(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return (
    `${date.getUTCFullYear()}` +
    `${pad(date.getUTCMonth() + 1)}` +
    `${pad(date.getUTCDate())}T` +
    `${pad(date.getUTCHours())}` +
    `${pad(date.getUTCMinutes())}` +
    `${pad(date.getUTCSeconds())}Z`
  );
}

function escapeIcsText(val: string): string {
  return val
    .replace(/\\/g, "\\\\")
    .replace(/\r?\n/g, "\\n")
    .replace(/,/g, "\\,")
    .replace(/;/g, "\\;");
}

export function hasCalendarEvent(opp: Opportunity): boolean {
  return Boolean(opp.next_event_date || opp.exam_date || opp.application_deadline);
}

export function downloadOpportunityIcs(opp: Opportunity): boolean {
  let rawDate: string | null | undefined = null;
  let prefix = "[Deadline]";

  if (opp.next_event_date) {
    rawDate = opp.next_event_date;
    prefix = `[${opp.pipeline_stage === "INTERVIEW" ? "Interview" : "OA/Interview"}]`;
  } else if (opp.exam_date) {
    rawDate = opp.exam_date;
    prefix = "[Exam]";
  } else if (opp.application_deadline) {
    rawDate = opp.application_deadline;
    prefix = "[Deadline]";
  }

  if (!rawDate) return false;

  const start = new Date(rawDate);
  if (isNaN(start.getTime())) return false;
  const end = new Date(start.getTime() + 60 * 60 * 1000);

  const summary = `${prefix} ${opp.title} @ ${opp.company}`;
  const descParts = [
    opp.apply_url || opp.source_url ? `Apply URL: ${opp.apply_url || opp.source_url}` : "",
    opp.user_notes ? `Notes: ${opp.user_notes}` : "",
    opp.description ? opp.description.slice(0, 240) : "",
  ].filter(Boolean);

  const lines = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//AI Career Filter//Career Radar//EN",
    "BEGIN:VEVENT",
    `UID:${opp.id}@ai-career-filter`,
    `DTSTAMP:${toIcsUtc(new Date())}`,
    `DTSTART:${toIcsUtc(start)}`,
    `DTEND:${toIcsUtc(end)}`,
    `SUMMARY:${escapeIcsText(summary)}`,
    `DESCRIPTION:${escapeIcsText(descParts.join("\n"))}`,
    opp.apply_url || opp.source_url ? `URL:${opp.apply_url || opp.source_url}` : "",
    "END:VEVENT",
    "END:VCALENDAR",
  ].filter(Boolean);

  const blob = new Blob([lines.join("\r\n")], { type: "text/calendar;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${(opp.company || "career").toLowerCase().replace(/[^a-z0-9]+/g, "-")}-event.ics`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
  return true;
}
