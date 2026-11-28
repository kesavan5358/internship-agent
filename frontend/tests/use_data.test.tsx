import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import Dashboard from "../app/workspace";

beforeEach(() => {
  sessionStorage.setItem("internship-session-token", "test-token");
  window.location.hash = "";
});

type Deferred<T> = {
  promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (reason?: unknown) => void;
};

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const json = (value: unknown) =>
  new Response(JSON.stringify(value), {
    headers: { "Content-Type": "application/json" },
  });

function overviewMetric() {
  return screen.getByText("Jobs discovered").closest(".metric");
}

const baseApplication = {
  id: 1,
  job_id: 1,
  company: "Harbour Security Advisory",
  role: "Cybersecurity Intern",
  location: "Dubai, UAE",
  application_url: "https://example.test/apply/1",
  score: 80,
  status: "Evaluated",
  interview_status: "",
  followup_at: null,
  notes: "",
  applied_at: null,
};

it("keeps loaded data visible while the same resource refetches", async () => {
  const overview: Deferred<Response>[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    if (url.endsWith("/api/overview")) {
      const next = deferred<Response>();
      overview.push(next);
      return next.promise;
    }
    return json([]);
  });
  const user = userEvent.setup();
  render(<Dashboard />);

  await waitFor(() => expect(overview).toHaveLength(1));
  expect(screen.getByText("Loading local records…")).toBeInTheDocument();
  overview[0].resolve(json({ jobs_discovered: 3 }));
  await waitFor(() => expect(overviewMetric()).toHaveTextContent("3"));

  await user.click(screen.getByRole("button", { name: /Refresh/ }));
  await waitFor(() => expect(overview).toHaveLength(2));

  // The same-path background refetch must not blank the loaded panel.
  expect(overviewMetric()).toHaveTextContent("3");
  expect(
    screen
      .getByRole("heading", { name: "Your search at a glance" })
      .closest(".panel"),
  ).not.toHaveTextContent("Loading local records…");

  overview[1].resolve(json({ jobs_discovered: 8 }));
  await waitFor(() => expect(overviewMetric()).toHaveTextContent("8"));
});

it("keeps loaded data after a background refetch fails and while retrying", async () => {
  const overview: Deferred<Response>[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    if (url.endsWith("/api/overview")) {
      const next = deferred<Response>();
      overview.push(next);
      return next.promise;
    }
    return json([]);
  });
  const user = userEvent.setup();
  render(<Dashboard />);

  await waitFor(() => expect(overview).toHaveLength(1));
  overview[0].resolve(json({ jobs_discovered: 3 }));
  await waitFor(() => expect(overviewMetric()).toHaveTextContent("3"));

  await user.click(screen.getByRole("button", { name: /Refresh/ }));
  await waitFor(() => expect(overview).toHaveLength(2));
  overview[1].reject(new Error("network down"));

  // The failed background refetch keeps the last value and reports the error.
  await waitFor(() =>
    expect(screen.getByRole("alert")).toHaveTextContent(
      /Cannot reach the local backend/,
    ),
  );
  expect(overviewMetric()).toHaveTextContent("3");

  await user.click(screen.getByRole("button", { name: /Refresh/ }));
  await waitFor(() => expect(overview).toHaveLength(3));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(overviewMetric()).toHaveTextContent("3");

  overview[2].resolve(json({ jobs_discovered: 8 }));
  await waitFor(() => expect(overviewMetric()).toHaveTextContent("8"));
});

it("keeps the current Tracker row while a mutation refetch is pending", async () => {
  const lists: Deferred<Response>[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = new URL(String(input));
    if (url.pathname === "/api/applications" && init?.method === undefined) {
      const next = deferred<Response>();
      lists.push(next);
      return next.promise;
    }
    if (url.pathname === "/api/applications/1" && init?.method === "PATCH")
      return json({ ...baseApplication, status: "Submitted" });
    return json([]);
  });
  const user = userEvent.setup();
  render(<Dashboard />);

  await user.click(screen.getByRole("button", { name: "Tracker" }));
  await waitFor(() => expect(lists).toHaveLength(1));
  lists[0].resolve(json([baseApplication]));

  const summary = await screen.findByText(/Harbour Security Advisory/);
  await user.click(summary);
  const form = summary.closest("details")?.querySelector("form");
  expect(form).not.toBeNull();
  await user.selectOptions(within(form!).getByRole("combobox"), "Submitted");
  await user.click(
    within(form!).getByRole("button", { name: "Save application" }),
  );

  await waitFor(() => expect(lists).toHaveLength(2));
  // While the after-mutation refetch is pending, the saved row must stay put.
  expect(
    screen.getByText(/Harbour Security Advisory/),
  ).toBeInTheDocument();

  lists[1].resolve(json([{ ...baseApplication, status: "Submitted" }]));
  await waitFor(() =>
    expect(screen.getAllByText("Submitted").length).toBeGreaterThan(0),
  );
});

it("does not show records from a previous filter while a new query loads", async () => {
  const lists: Deferred<Response>[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = new URL(String(input));
    if (url.pathname === "/api/applications" && init?.method === undefined) {
      const next = deferred<Response>();
      lists.push(next);
      return next.promise;
    }
    return json([]);
  });
  const user = userEvent.setup();
  render(<Dashboard />);

  await user.click(screen.getByRole("button", { name: "Tracker" }));
  await waitFor(() => expect(lists).toHaveLength(1));
  lists[0].resolve(json([baseApplication]));
  await screen.findByText(/Harbour Security Advisory/);

  fireEvent.change(screen.getByLabelText("Company"), {
    target: { value: "Beta" },
  });
  await waitFor(() => expect(lists).toHaveLength(2));

  // A different query path must not keep rendering the previous query's rows.
  expect(screen.queryByText(/Harbour Security Advisory/)).not.toBeInTheDocument();
  expect(screen.getByText("Loading local records…")).toBeInTheDocument();

  lists[1].resolve(
    json([
      {
        ...baseApplication,
        id: 2,
        company: "Beta Systems",
        role: "Backend Intern",
      },
    ]),
  );
  expect(await screen.findByText(/Beta Systems/)).toBeInTheDocument();
  expect(screen.queryByText(/Harbour Security Advisory/)).not.toBeInTheDocument();
});

it("ignores a superseded refetch that resolves after the newest one", async () => {
  const overview: Deferred<Response>[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    if (url.endsWith("/api/overview")) {
      const next = deferred<Response>();
      overview.push(next);
      return next.promise;
    }
    return json([]);
  });
  const user = userEvent.setup();
  render(<Dashboard />);

  await waitFor(() => expect(overview).toHaveLength(1));
  overview[0].resolve(json({ jobs_discovered: 1 }));
  await waitFor(() => expect(overviewMetric()).toHaveTextContent("1"));

  await user.click(screen.getByRole("button", { name: /Refresh/ }));
  await waitFor(() => expect(overview).toHaveLength(2));
  await user.click(screen.getByRole("button", { name: /Refresh/ }));
  await waitFor(() => expect(overview).toHaveLength(3));

  overview[2].resolve(json({ jobs_discovered: 3 }));
  await waitFor(() => expect(overviewMetric()).toHaveTextContent("3"));

  overview[1].resolve(json({ jobs_discovered: 2 }));
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(overviewMetric()).toHaveTextContent("3");
});
