/*
 * Copyright (C) GMS Inc - All Rights Reserved
 * This file is part of GMSCloud. - Proprietary and confidential
 * Unauthorized copying of this file, via any medium is strictly prohibited
 *
 * Purpose      : Unit tests for useSessionContext hook (EDEN SessionContext)
 */

import React from "react";
import { renderHook } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useSessionContext, deriveCurrentEntity } from "./useSessionContext";
import { FEATURE_FLAGS } from "../constants/FeatureFlag";

const wrapperAt =
  (path: string, state?: any) =>
  ({ children }: { children: React.ReactNode }) =>
    (
      <MemoryRouter initialEntries={[{ pathname: path, state }]}>
        {children}
      </MemoryRouter>
    );

describe("deriveCurrentEntity", () => {
  test("prefers the exact id when project state has both id and name", () => {
    // id is preferred over name -- the backend resolves an id exactly,
    // immune to the duplicate-name problem in real data.
    const entity = deriveCurrentEntity("/ganttCharts", {
      project: { id: "1", name: "SYN-Roof Replacement" },
    });
    expect(entity).toEqual({ type: "project", id: "1" });
  });

  test("falls back to name when only a name is present", () => {
    const entity = deriveCurrentEntity("/ganttCharts", {
      project: { projectName: "SYN-Deck Build" },
    });
    expect(entity).toEqual({ type: "project", name: "SYN-Deck Build" });
  });

  test("reads a bare rowData projectId on the Project Information page", () => {
    // ProjectInformation carries only state.rowData (the projectId), no
    // project object -- this is the page that previously got no context.
    const entity = deriveCurrentEntity("/soldproduction/projectinformation", {
      rowData: "9000001",
    });
    expect(entity).toEqual({ type: "project", id: "9000001" });
  });

  test("recognizes all project-scoped sub-pages", () => {
    for (const path of [
      "/salesestimate/projectinformation",
      "/soldproduction/projectinformation/deliveryslip",
      "/soldproduction/projectinformation/invoiceview",
      "/soldproduction/projectinformation/invoicePreview",
    ]) {
      expect(deriveCurrentEntity(path, { rowData: "9000003" })).toEqual({
        type: "project",
        id: "9000003",
      });
    }
  });

  test("ignores a non-scalar rowData (avoids a '[object Object]' id)", () => {
    expect(
      deriveCurrentEntity("/soldproduction/projectinformation", {
        rowData: { nested: "oops" },
      })
    ).toBeUndefined();
  });

  test("returns undefined on non-entity-scoped routes", () => {
    expect(
      deriveCurrentEntity("/dashboard", { project: { name: "SYN-X" } })
    ).toBeUndefined();
  });

  test("returns undefined when no project id or name in state", () => {
    expect(deriveCurrentEntity("/ganttCharts", undefined)).toBeUndefined();
    expect(deriveCurrentEntity("/ganttCharts", {})).toBeUndefined();
    expect(
      deriveCurrentEntity("/ganttCharts", { project: {} })
    ).toBeUndefined();
  });

  describe("ENABLE_EDEN_PROJECT_CONTEXT kill switch", () => {
    const original = FEATURE_FLAGS.ENABLE_EDEN_PROJECT_CONTEXT;
    afterEach(() => {
      FEATURE_FLAGS.ENABLE_EDEN_PROJECT_CONTEXT = original;
    });

    test("derives the project entity when the flag is on", () => {
      FEATURE_FLAGS.ENABLE_EDEN_PROJECT_CONTEXT = true;
      expect(
        deriveCurrentEntity("/soldproduction/projectinformation", {
          rowData: "9000001",
        })
      ).toEqual({ type: "project", id: "9000001" });
    });

    test("omits the project entity when the flag is off, even on a project-scoped route with valid state", () => {
      FEATURE_FLAGS.ENABLE_EDEN_PROJECT_CONTEXT = false;
      expect(
        deriveCurrentEntity("/soldproduction/projectinformation", {
          rowData: "9000001",
        })
      ).toBeUndefined();
      expect(
        deriveCurrentEntity("/ganttCharts", {
          project: { id: "7", name: "SYN-Kitchen Remodel" },
        })
      ).toBeUndefined();
    });
  });
});

describe("useSessionContext", () => {
  test("returns currentRoute from router location", () => {
    const { result } = renderHook(() => useSessionContext(), {
      wrapper: wrapperAt("/salesestimate"),
    });
    const ctx = result.current();
    expect(ctx.currentRoute).toBe("/salesestimate");
    expect(ctx.currentEntity).toBeUndefined();
    expect(ctx.routeHistory).toEqual(["/salesestimate"]);
  });

  test("includes project entity (by id) on /ganttCharts", () => {
    const { result } = renderHook(() => useSessionContext(), {
      wrapper: wrapperAt("/ganttCharts", {
        project: { id: "7", name: "SYN-Kitchen Remodel" },
      }),
    });
    const ctx = result.current();
    expect(ctx.currentEntity).toEqual({ type: "project", id: "7" });
  });

  test("timeOnPage is a non-negative number of seconds", () => {
    const { result } = renderHook(() => useSessionContext(), {
      wrapper: wrapperAt("/dashboard"),
    });
    const ctx = result.current();
    expect(ctx.timeOnPage).toBeGreaterThanOrEqual(0);
    expect(Number.isInteger(ctx.timeOnPage)).toBe(true);
  });

  test("omits currentEntity end-to-end when ENABLE_EDEN_PROJECT_CONTEXT is off", () => {
    const original = FEATURE_FLAGS.ENABLE_EDEN_PROJECT_CONTEXT;
    FEATURE_FLAGS.ENABLE_EDEN_PROJECT_CONTEXT = false;
    try {
      const { result } = renderHook(() => useSessionContext(), {
        wrapper: wrapperAt("/ganttCharts", {
          project: { id: "7", name: "SYN-Kitchen Remodel" },
        }),
      });
      expect(result.current().currentEntity).toBeUndefined();
    } finally {
      FEATURE_FLAGS.ENABLE_EDEN_PROJECT_CONTEXT = original;
    }
  });
});
