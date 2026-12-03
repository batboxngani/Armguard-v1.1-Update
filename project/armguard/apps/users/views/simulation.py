"""OREX withdrawal simulation: start/background runner/status/reset/results.

Split from the monolithic views.py (ARCH-01 fix).
"""
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.contrib import messages
from django.shortcuts import redirect, render, get_object_or_404
from django.http import JsonResponse


@login_required
@require_POST
def simulate_orex_run(request):
    """
    Start an OREX withdrawal simulation in a background thread and return
    to the dashboard immediately.  The thread writes progress and results
    to a SimulationRun record so the dashboard widget can poll for status.
    Superuser-only.
    """
    if not request.user.is_superuser:
        messages.error(request, 'Only superusers can run the OREX simulation.')
        return redirect('system-settings')

    try:
        count    = max(1, min(int(request.POST.get('sim_count', 114)), 500))
        operator = (request.POST.get('sim_operator', '').strip() or request.user.username)[:150]
        commit   = request.POST.get('sim_commit') == '1'
        delay    = max(0, min(int(request.POST.get('sim_delay', 5)), 60))
    except (ValueError, TypeError):
        messages.error(request, 'Invalid simulation parameters.')
        return redirect('system-settings')

    from armguard.apps.users.models import SimulationRun
    from django.db import transaction as _db_transaction
    import threading

    # SEC-04/ARCH-04 fix: the exists()-check-then-create() guard was not atomic,
    # so two concurrent requests could both pass the check before either row
    # was created, starting two simulation threads. select_for_update() inside
    # atomic() serializes concurrent requests on the same guard query so only
    # one can win the race.
    with _db_transaction.atomic():
        if SimulationRun.objects.select_for_update().filter(status__in=['queued', 'running']).exists():
            messages.warning(request, 'A simulation is already in progress. Check the Dashboard for status.')
            return redirect('dashboard')

        run = SimulationRun.objects.create(
            operator=operator,
            commit=commit,
            sim_count=count,
            delay_seconds=delay,
            started_by=request.user,
        )

    t = threading.Thread(
        target=_run_orex_background,
        args=(str(run.run_id), request.user.pk),
        # ARCH-04 fix: daemon=True so this thread cannot block interpreter/worker
        # shutdown. SimulationRun progress is persisted to the DB, so a worker
        # restart mid-simulation is recoverable from the dashboard's perspective.
        daemon=True,
    )
    t.start()

    mode = 'COMMIT' if commit else 'DRY-RUN'
    messages.info(
        request,
        f'OREX simulation started [{mode}] — {count} personnel, {delay}s/transaction. '
        f'Check the Dashboard for live progress.',
    )
    return redirect('dashboard')


def _run_orex_background(run_id, user_pk):
    """
    Background thread: runs the OREX simulation with per-transaction delay,
    writes progress back to SimulationRun, then marks it completed/error.
    DB connection is closed when the thread exits (thread-local connection).
    """
    from armguard.apps.users.models import SimulationRun, ActivityLog, AuditLog
    from armguard.apps.personnel.models import Personnel
    from armguard.apps.inventory.models import Rifle, FirearmDiscrepancy
    from armguard.apps.transactions.models import Transaction
    from django.contrib.auth import get_user_model
    from django.core.exceptions import ValidationError
    from django.utils import timezone
    from django.db import connection as _db_conn
    import datetime
    import time as _time

    try:
        run = SimulationRun.objects.get(run_id=run_id)
        run.status = SimulationRun.STATUS_RUNNING
        run.save(update_fields=['status'])

        User = get_user_model()
        try:
            user = User.objects.get(pk=user_pk)
        except User.DoesNotExist:
            user = None

        count     = run.sim_count
        operator  = run.operator
        commit    = run.commit
        delay_s   = run.delay_seconds

        personnel_list = list(
            Personnel.objects
            .filter(status='Active', rifle_item_issued__isnull=True)
            .order_by('Personnel_ID')[:count]
        )
        discrepant_ids = set(
            FirearmDiscrepancy.objects
            .filter(rifle__isnull=False, status='Open')
            .values_list('rifle_id', flat=True)
        )
        available_rifles = list(
            Rifle.objects
            .filter(item_status='Available')
            .exclude(item_id__in=discrepant_ids)
            .order_by('item_number')
        )

        if not personnel_list or not available_rifles:
            SimulationRun.objects.filter(run_id=run_id).update(
                status=SimulationRun.STATUS_ERROR,
                error_message='No Active personnel without a rifle, or no Available rifles.',
                completed_at=timezone.now(),
            )
            return

        # ── OREX loadout from TransactionPurpose ──────────────────────────────
        from armguard.apps.transactions.models import TransactionPurpose as _TxnPurpose
        from armguard.apps.inventory.models import Magazine as _Magazine

        _tp_orex = _TxnPurpose.get_by_name('OREX')

        # Magazine pool selection is now done per-transaction inside the loop
        # because different rifle models require different magazine calibers:
        #   M14 Rifle 7.62mm     → 'M14' capacity (Mag Assy, 7.62mm: M14)
        #   M4 14.5" DGIS EMTAN  → 'EMTAN' type   (Mag Assy, 5.56mm: EMTAN)
        #   All other 5.56mm     → '20-rounds' or '30-rounds' alloy pool
        # Pre-cache pool objects keyed by capacity to avoid N queries per pair.
        from armguard.apps.inventory.models import MAG_WEAPON_COMPATIBILITY as _MAG_COMPAT
        _mag_pool_cache = {}

        def _get_orex_mag_pool(rifle_model):
            """Return the best available magazine pool for the given rifle model."""
            allowed_types = [t for t, ms in _MAG_COMPAT.items() if rifle_model in ms]
            if not allowed_types:
                return None
            pool = (
                _Magazine.objects
                .filter(weapon_type='Rifle', type__in=allowed_types, quantity__gt=0)
                .order_by('-quantity')
                .first()
            )
            return pool

        _rifle_mag_qty = 1  # OREX standard: 1 magazine per rifle

        _rifle_sling_qty = (_tp_orex.rifle_sling_qty if _tp_orex and _tp_orex.rifle_sling_qty else None)
        _bandoleer_qty   = (_tp_orex.bandoleer_qty   if _tp_orex and _tp_orex.bandoleer_qty   else None)

        pairs      = list(zip(personnel_list, available_rifles))
        _pairs_needed = len(pairs)

        # Pre-flight: if accessory pools don't have enough stock for all pairs,
        # skip those accessories to avoid mid-run failures.
        from armguard.apps.inventory.models import Accessory as _Accessory
        if _rifle_sling_qty:
            _sling_pool = _Accessory.objects.filter(type='Rifle Sling').order_by('-quantity').first()
            if not _sling_pool or _sling_pool.quantity < _pairs_needed * _rifle_sling_qty:
                _rifle_sling_qty = None  # not enough stock — skip slings
        if _bandoleer_qty:
            _bando_pool = _Accessory.objects.filter(type='Bandoleer').order_by('-quantity').first()
            if not _bando_pool or _bando_pool.quantity < _pairs_needed * _bandoleer_qty:
                _bandoleer_qty = None  # not enough stock — skip bandoleers
        skip_count = len(personnel_list) - len(pairs)
        ok_count   = 0
        err_count  = 0
        results    = []
        return_by  = timezone.now() + datetime.timedelta(hours=24)
        wall_start = _time.perf_counter()

        SimulationRun.objects.filter(run_id=run_id).update(
            total=len(pairs) + skip_count,
            skip_count=skip_count,
        )

        for idx, (person, rifle) in enumerate(pairs, start=1):
            person_name = f'{person.rank or ""} {person.first_name} {person.last_name}'.strip()
            # Select magazine pool caliber-matched to this specific rifle model.
            _rifle_model = getattr(rifle, 'model', '')
            _rifle_mag_pool = _mag_pool_cache.get(_rifle_model)
            if _rifle_mag_pool is None:
                _rifle_mag_pool = _get_orex_mag_pool(_rifle_model)
                # Cache even None so we don't re-query for same model that has no stock.
                _mag_pool_cache[_rifle_model] = _rifle_mag_pool
            txn = Transaction(
                transaction_type='Withdrawal',
                issuance_type='TR (Temporary Receipt)',
                purpose='OREX',
                personnel=person,
                rifle=rifle,
                transaction_personnel=operator,
                return_by=return_by,
                rifle_magazine=_rifle_mag_pool,
                rifle_magazine_quantity=_rifle_mag_qty if _rifle_mag_pool else None,
                rifle_sling_quantity=_rifle_sling_qty,
                bandoleer_quantity=_bandoleer_qty,
            )
            try:
                txn.full_clean()
            except ValidationError as exc:
                err_count += 1
                note = '; '.join(
                    m for msgs in exc.message_dict.values() for m in msgs
                ) if hasattr(exc, 'message_dict') else str(exc)
                results.append([idx, person.Personnel_ID, person_name, rifle.item_id, 'error', note])
            else:
                if commit:
                    _saved = False
                    _save_exc = None
                    for _attempt in range(4):  # up to 4 attempts with backoff
                        try:
                            txn.save(user=user)
                            _saved = True
                            break
                        except Exception as _exc:
                            _save_exc = _exc
                            if 'database is locked' in str(_exc).lower() and _attempt < 3:
                                _time.sleep(2 ** _attempt)  # 1s, 2s, 4s
                                continue
                            break
                    if _saved:
                        ok_count += 1
                        results.append([idx, person.Personnel_ID, person_name, rifle.item_id, 'saved', ''])
                    else:
                        err_count += 1
                        results.append([idx, person.Personnel_ID, person_name, rifle.item_id, 'error', str(_save_exc)[:120]])
                else:
                    ok_count += 1
                    results.append([idx, person.Personnel_ID, person_name, rifle.item_id, 'dry-ok', ''])

            # Atomic progress update — other readers see this while thread runs
            SimulationRun.objects.filter(run_id=run_id).update(
                progress=idx,
                ok_count=ok_count,
                err_count=err_count,
            )

            if delay_s > 0:
                _time.sleep(delay_s)

        wall_time  = _time.perf_counter() - wall_start
        mode_label = 'COMMIT' if commit else 'DRY-RUN'

        # Write audit logs
        if user:
            ActivityLog.objects.create(
                user=user,
                ip_address=None,
                user_agent='SimulationThread/background',
                method='POST',
                path='/users/settings/simulate-orex/',
                view_name='settings-simulate-orex',
                flag='NORMAL',
                status_code=200,
                response_ms=int(wall_time * 1000),
            )
            AuditLog.objects.create(
                user=user,
                action='OTHER',
                model_name='Transaction',
                object_pk='—',
                message=(
                    f'OREX simulation [{mode_label}] by {operator}: '
                    f'{ok_count} ok, {err_count} error(s), {skip_count} skipped '
                    f'out of {len(pairs) + skip_count} personnel in {wall_time:.1f}s '
                    f'({delay_s}s/transaction)'
                ),
                ip_address=None,
                user_agent='SimulationThread/background',
            )

        SimulationRun.objects.filter(run_id=run_id).update(
            status=SimulationRun.STATUS_COMPLETED,
            ok_count=ok_count,
            err_count=err_count,
            wall_time=round(wall_time, 2),
            results_json=results,
            completed_at=timezone.now(),
        )

    except Exception as exc:
        try:
            from django.utils import timezone as _tz
            SimulationRun.objects.filter(run_id=run_id).update(
                status='error',
                error_message=str(exc)[:500],
                completed_at=_tz.now(),
            )
        except Exception:
            pass
    finally:
        _db_conn.close()


@login_required
def simulate_orex_status_json(request):
    """Return status of the most recent SimulationRun as JSON. Superuser only."""
    if not request.user.is_superuser:
        return JsonResponse({'error': 'Forbidden'}, status=403)

    from armguard.apps.users.models import SimulationRun
    from django.utils import timezone as _tz
    import datetime

    # Auto-expire runs stuck in queued/running for > 30 minutes
    stale_cutoff = _tz.now() - datetime.timedelta(minutes=30)
    SimulationRun.objects.filter(
        status__in=['queued', 'running'],
        started_at__lt=stale_cutoff,
    ).update(
        status='error',
        error_message='Run expired — no progress in 30 minutes (server may have restarted).',
        completed_at=_tz.now(),
    )

    run = SimulationRun.objects.first()
    if not run:
        return JsonResponse({'status': 'none'})

    pct = round(run.progress / run.total * 100) if run.total > 0 else 0
    return JsonResponse({
        'status':        run.status,
        'run_id':        str(run.run_id),
        'operator':      run.operator,
        'commit':        run.commit,
        'sim_count':     run.sim_count,
        'delay_seconds': run.delay_seconds,
        'ok_count':      run.ok_count,
        'err_count':     run.err_count,
        'skip_count':    run.skip_count,
        'total':         run.total,
        'progress':      run.progress,
        'pct':           pct,
        'wall_time':     run.wall_time,
        'error_message': run.error_message,
        'started_at':    run.started_at.isoformat(),
        'completed_at':  run.completed_at.isoformat() if run.completed_at else None,
    })


@login_required
@require_POST
def simulate_orex_reset(request):
    """Force-cancel a stuck queued/running SimulationRun. Superuser only."""
    if not request.user.is_superuser:
        return JsonResponse({'error': 'Forbidden'}, status=403)

    from armguard.apps.users.models import SimulationRun
    from django.utils import timezone as _tz

    run_id = request.POST.get('run_id', '').strip()
    qs = SimulationRun.objects.filter(status__in=['queued', 'running'])
    if run_id:
        qs = qs.filter(run_id=run_id)

    updated = qs.update(
        status='error',
        error_message=f'Manually reset by {request.user.username}.',
        completed_at=_tz.now(),
    )
    if updated:
        messages.success(request, f'Simulation run reset ({updated} record(s) cleared).')
    else:
        messages.warning(request, 'No active simulation run found to reset.')
    return redirect('dashboard')


@login_required
def simulate_orex_results(request, run_id):
    """Show the per-row results table for a completed SimulationRun. Superuser only."""
    if not request.user.is_superuser:
        messages.error(request, 'Only superusers can view simulation results.')
        return redirect('dashboard')

    from armguard.apps.users.models import SimulationRun
    run = get_object_or_404(SimulationRun, run_id=run_id)

    return render(request, 'users/sim_orex_results.html', {
        'run':        run,
        'results':    run.results_json,
        'ok_count':   run.ok_count,
        'err_count':  run.err_count,
        'skip_count': run.skip_count,
        'total':      run.total,
        'wall_time':  run.wall_time,
        'commit':     run.commit,
        'operator':   run.operator,
    })
