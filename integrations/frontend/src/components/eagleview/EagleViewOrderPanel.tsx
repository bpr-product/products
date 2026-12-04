/*
* Copyright (C) GMS Inc - All Rights Reserved
* This file is part of GMSCloud. - Proprietary and confidential
* Unauthorized copying of this file, via any medium is strictly prohibited
 * Adapted from the existing measurement order workflow for this private feature review.
 */
import React, { useState } from "react";
import { getRequest, getServiceRequest, orderRequest, statusTrack } from "../../services/MeasurementService";

type Props = {
  assetId: string;
  accessToken: string;
  requestedBy: string;
  subscriberId: number;
};

/** Narrow UI for the measurement workflow; parent supplies authenticated context. */
export default function EagleViewOrderPanel({ assetId, accessToken, requestedBy, subscriberId }: Props) {
  const [modified, setModified] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<unknown>(null);

  async function run(operation: () => Promise<any>) {
    setBusy(true);
    setError("");
    try {
      const response = await operation();
      if (response?.ok === false) throw new Error("Request failed.");
      setResult(response?.data ?? response);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Measurement request failed.");
    } finally {
      setBusy(false);
    }
  }

  async function placeOrder() {
    if (!window.confirm("Place an EagleView order? Provider charges may apply.")) return;
    await run(async () => {
      const response = await orderRequest({
        requestedBy, status: "Active", invalid: false,
        serviceSubscriber: subscriberId,
        request: { assetId, isModified: modified },
        requestedByType: "Customer",
      }, accessToken);
      if (response?.data !== true) throw new Error("Order request failed.");
      return statusTrack([assetId], accessToken);
    });
  }

  return (
    <section aria-label="EagleView measurements">
      <h2>EagleView measurements</h2>
      <label><input type="checkbox" checked={modified} onChange={e => setModified(e.target.checked)} /> Property recently modified</label>
      <div>
        <button disabled={busy || !assetId || !subscriberId} onClick={placeOrder}>Place order</button>
        <button disabled={busy || !assetId} onClick={() => run(() => getServiceRequest([assetId], accessToken))}>Existing orders</button>
        <button disabled={busy || !assetId} onClick={() => run(() => statusTrack([assetId], accessToken))}>Track status</button>
        <button disabled={busy || !assetId} onClick={() => run(() => getRequest(assetId, accessToken))}>Get report</button>
      </div>
      {busy && <p role="status">Loading…</p>}
      {error && <p role="alert">{error}</p>}
      {result !== null && <pre>{JSON.stringify(result, null, 2)}</pre>}
    </section>
  );
}
