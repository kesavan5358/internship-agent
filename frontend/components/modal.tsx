import { useEffect, useRef, useState } from "react";
import { request } from "@/lib/api";

export function ReceiptModal({
  applicationId,
  onClose,
}: {
  applicationId: number;
  onClose: () => void;
}) {
  const [src, setSrc] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeBtnRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    let active = true;
    let objectUrl: string | null = null;
    request<Blob>(`/api/review/${applicationId}/receipt`, {}, true)
      .then((blob) => {
        if (!active) return;
        objectUrl = URL.createObjectURL(blob);
        setSrc(objectUrl);
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : "Failed to load receipt");
      });

    return () => {
      active = false;
      if (objectUrl) {
        URL.revokeObjectURL(objectUrl);
      }
    };
  }, [applicationId]);

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    closeBtnRef.current?.focus();
    return () => {
      if (previous && previous.isConnected) {
        previous.focus();
      }
    };
  }, []);

  const handleKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "Escape") {
      e.preventDefault();
      onClose();
      return;
    }
    if (e.key !== "Tab") return;
    const dialog = dialogRef.current;
    if (!dialog) return;
    const focusables = Array.from(
      dialog.querySelectorAll<HTMLElement>(
        "button, [href], [tabindex]:not([tabindex=\"-1\"])",
      ),
    );
    if (!focusables.length) return;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (e.shiftKey) {
      if (document.activeElement === first) {
        e.preventDefault();
        last.focus();
      }
    } else {
      if (document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    }
  };

  return (
    <div
      ref={dialogRef}
      className="receipt-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Submission receipt"
      onKeyDown={handleKeyDown}
    >
      <div className="receipt-modal-content">
        <div className="receipt-modal-header">
          <h3>Submission receipt</h3>
          <button
            ref={closeBtnRef}
            type="button"
            className="secondary"
            onClick={onClose}
          >
            Close
          </button>
        </div>
        {error && <p className="danger-text">{error}</p>}
        {!error && !src && <p className="muted">Loading receipt...</p>}
        {src && (
          <img src={src} alt="Submission receipt" className="receipt-image" />
        )}
      </div>
    </div>
  );
}

