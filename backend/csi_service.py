"""The same ray tracer and atomic archive publication for FastAPI and local tools."""
import errno

from .archive_fs import UnsafeStorage
from .csi_appearance import Appearance
from .csi_runs import CsiRunRequest, solve_csi_run
from .csi_store import CsiArchiveMismatch, CsiRunStore
from .simulation_jobs import SimulationFailure, SimulationJobContext


def capture_archived_csi(store: CsiRunStore, req: CsiRunRequest, context: SimulationJobContext | None = None,
                         *, refinement: dict | None = None, appearance: Appearance = Appearance("geometry"),
                         origin: dict | None = None) -> dict:
    if req.projectId is None:
        raise ValueError("Archiving requires a project ID")
    checkpoint = context.checkpoint if context else None
    try:
        if checkpoint is not None:
            checkpoint()  # Cancellation during preflight must not create a staging entry.
        project_dir = store.project(req.projectId, create=True)
        run = solve_csi_run(req, staging_parent=project_dir, checkpoint=checkpoint, refinement=refinement)
        if origin is not None:
            # Stored inside the checksummed summary before the atomic rename.
            # After a crash this lets the agent reconcile a lost job receipt.
            run.summary["agentSource"] = origin
        store.publish(req.projectId, run, checkpoint=checkpoint, appearance=appearance,
                      before_publish=context.commit if context else None)
        return run.summary
    except CsiArchiveMismatch as exc:
        raise SimulationFailure(exc.code, str(exc)) from exc
    except UnsafeStorage as exc:
        raise SimulationFailure("CSI_ARCHIVE_LOCATION", "Cannot verify the project storage location.") from exc
    except OSError as exc:
        if exc.errno in (errno.ENOTSUP, errno.ENOSYS):
            raise SimulationFailure("CSI_ARCHIVE_UNSUPPORTED", "Storage requires atomic no-replace publication.") from exc
        raise SimulationFailure("CSI_ARCHIVE_IO",
                                f"CSI run could not be saved to project history: {exc.strerror or exc}") from exc
