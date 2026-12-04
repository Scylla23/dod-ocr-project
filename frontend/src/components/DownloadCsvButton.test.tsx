import { act, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";

import { useApp } from "../store";
import { DownloadCsvButton } from "./DownloadCsvButton";

it("blocks an empty export after extraction fails and enables it once a field has a value", () => {
  useApp.getState().setSession({
    session_id: "test",
    page_count: 2,
    schema: [{ name: "title", type: "string", removable: false }],
    values: { title: " " },
    original_extracted: { title: "" },
    extraction_errors: [1, 2],
    citations: {},
    confidences: {},
  });
  render(<DownloadCsvButton />);

  const download = screen.getByRole<HTMLButtonElement>("button", { name: "Download CSV" });
  expect(download.disabled).toBe(true);

  act(() => useApp.getState().setFieldValue("title", "Extracted document"));
  expect(download.disabled).toBe(false);
});
