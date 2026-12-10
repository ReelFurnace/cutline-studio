import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { PlanInspector } from "./PlanInspector";
import { contextFromDocument } from "./contract";
import { createPlanReads } from "./read-client";
import "./inspector.css";
import { CreateReceiptObserver } from "./CreateReceiptObserver";
import { receiptScopeFromDocument } from "./create-receipt-context";

const receiptRoot = document.getElementById("create-receipt-root");
if (receiptRoot) {
  try {
    const scope = receiptScopeFromDocument(document);
    createRoot(receiptRoot).render(<StrictMode><CreateReceiptObserver scope={scope}/></StrictMode>);
  } catch {
    receiptRoot.textContent = "The receipt view is unavailable. Keep the original saved request and recovery controls.";
    receiptRoot.setAttribute("role", "alert");
  }
}

const root = document.getElementById("plan-inspector-root");
if (root) {
  try {
    const context = contextFromDocument(document), reads = createPlanReads(context);
    createRoot(root).render(<StrictMode><PlanInspector context={context} reads={reads}/></StrictMode>);
  } catch {
    root.textContent = "The signed-in page context could not be checked. Open Plan inspector again from the current workspace. No action was sent.";
    root.setAttribute("role", "alert");
  }
}
