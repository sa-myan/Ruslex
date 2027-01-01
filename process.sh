#!/bin/sh
# All corpus and AI work happens on the VPS, outside the public web container.
set -eu
cd "$(dirname "$0")"

# Inspect only the compose verb and service. Job arguments may contain arbitrary text.
storage_action() {
  if [ "$1" = build ]; then echo build; return; fi
  if [ "$1" != run ]; then return; fi
  shift
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --rm|--no-deps|-d|-T) shift ;;
      --name) shift 2 ;;
      promoter) echo promoter; return ;;
      worker)
        if [ "${5:-}" != --help ]; then echo worker; fi
        return ;;
      *) return ;;
    esac
  done
}

compose() {
  storage_check=$(storage_action "$@")
  if [ -n "$storage_check" ]; then
    python3 -B scripts/storage.py check "$storage_check" || return $?
  fi
  docker compose -f docker-compose.processing.yml "$@" || return $?
  if [ "$storage_check" = promoter ]; then
    python3 -B scripts/storage.py maintain >&2 || echo 'Storage maintenance failed. Check ./manage.sh storage plan.' >&2
  fi
}

# The OpenCode home lives on a host bind mount. Docker can initially create
# that mount as root, so initialize its ownership once for the worker UID/GID.
# A small marker avoids launching a privileged setup container for every batch.
state_directory() {
  if [ ! -f .env ]; then
    echo 'Missing .env; run ./manage.sh init first.' >&2
    exit 1
  fi
  data_root=$(sed -n 's/^DATA_ROOT=//p' .env | tail -n 1)
  uid=$(sed -n 's/^PUID=//p' .env | tail -n 1)
  gid=$(sed -n 's/^PGID=//p' .env | tail -n 1)

  case "$data_root" in
    /*) ;;
    *) echo 'DATA_ROOT must be an absolute path in .env' >&2; exit 1 ;;
  esac
  case "$uid" in
    ''|*[!0-9]*) echo 'PUID must be numeric in .env' >&2; exit 1 ;;
  esac
  case "$gid" in
    ''|*[!0-9]*) echo 'PGID must be numeric in .env' >&2; exit 1 ;;
  esac
  if [ "$uid" -eq 0 ] || [ "$gid" -eq 0 ]; then
    echo 'The processing worker must not run as root; check PUID/PGID in .env.' >&2
    exit 1
  fi
  printf '%s/processing/state' "${data_root%/}"
}

ensure_state() {
  state=$(state_directory)
  # Use the container's configured UID, which may differ from the SSH user.
  configured_uid=$(sed -n 's/^PUID=//p' .env | tail -n 1)
  if [ ! -f "$state/.ruslex-ready-$configured_uid" ]; then
    setup_state
  fi
}

setup_state() {
  # Only this short-lived, network-isolated service runs as root. It repairs
  # the processing parent ownership and OpenCode state, not dictionary/Caddy.
  compose run --rm --no-deps state-init
}

setup_media() {
  state_directory >/dev/null
  compose run --rm --no-deps media-init
}

# Validate before starting a promotion. Keep nested provider catalogs and tags.
check_reference_model() {
  case "$1" in
    -*|/*|*/|*//*|*[[:space:]]*) ;;
    */*) return 0 ;;
  esac
  echo 'Use a full provider/model ID for reference review.' >&2
  exit 2
}

# A worker only sees a read-only database. All writes and the final rescan
# happen offline. Only genuinely new evidence can trigger another round.
finish_dictionary() {
  finish_model=$1
  finish_workers=$2
  finish_reuse=$3
  finish_scope=${4:-$finish_reuse}
  set --
  if [ -n "$finish_model" ]; then
    ensure_state
    set -- --model "$finish_model"
  fi
  if [ -n "$finish_reuse" ] && [ -n "$finish_model" ]; then
    compose run --rm --no-deps worker python -m processing.cli identity-audit run "$finish_reuse" --scope gaps "$@" --workers "$finish_workers"
  fi
  if [ -n "$finish_scope" ]; then
    set -- "$@" --recovery-workspace "$finish_scope"
  fi
  compose run --rm --no-deps promoter python -m processing.cli dictionary-resolve prepare --confirm "$@" ${finish_reuse:+--reuse "$finish_reuse"}
  # Allow one narrow first-link pass between full scans.
  for round in 1 2 3 4 5 6; do
    if [ -n "$finish_model" ]; then
      compose run --rm --no-deps worker python -m processing.cli dictionary-resolve run "$@" --workers "$finish_workers"
    fi
    report=$(compose run --rm --no-deps -T promoter python -m processing.cli dictionary-resolve apply --confirm "$@")
    printf '%s\n' "$report"
    case "$report" in
      *'"follow_up": true'*) ;;
      *) return 0 ;;
    esac
  done
  echo 'More evidence became eligible after six rounds. Saved decisions are retained.' >&2
  return 1
}

# Only a published release authorizes an incremental preparation.
refresh_learner_senses() {
  state_path=$(state_directory)
  if [ ! -f "${state_path%/state}/status/learner/active.json" ]; then
    echo 'No active learner release. Book saved. Publish a reviewed corpus plan to enable incremental cards.'
    return 0
  fi
  if [ -n "${RUSLEX_GUIDED_MODEL:-}" ] && [ -t 0 ]; then
    if ! receipt=$(compose run --rm --no-deps -T worker python -m processing.learner_senses refresh --workers "$1" --receipt); then
      echo 'Book saved. Card refresh incomplete. Resume with ./process.sh senses refresh.' >&2
      return 0
    fi
    case "$receipt" in
      *+) revision=${receipt%+}; label='PUBLISH WITH EXPRESSIONS'; set -- --include-expressions ;;
      *) revision=$receipt; label='PUBLISH'; set -- ;;
    esac
    case "$revision" in *[!a-f0-9]*) echo 'Check the saved preview before publishing.' >&2; return 0 ;; esac
    [ "${#revision}" -eq 64 ] || return 0
    printf 'Review the refreshed cards on the site. Type %s to save this revision, or Enter to leave it staged > ' "$label"
    IFS= read -r answer || answer=''
    if [ "$answer" = "$label" ]; then
      ./process.sh senses publish --confirm "$revision" "$@" ||
        echo 'Book saved. Card publication incomplete. Inspect the preview and retry publication separately.' >&2
    else
      echo 'Book saved. Refreshed cards remain staged.'
    fi
  else
    compose run --rm --no-deps -T worker python -m processing.learner_senses refresh --workers "$1" ||
      echo 'Book saved. Card refresh incomplete. Resume with ./process.sh senses refresh.' >&2
  fi
}

command=${1:-help}
shift || true
case "$command" in
  benchmark) exec python3 -B scripts/runner_benchmark.py "$@" ;;
  senses)
    case "${1:-}" in
      compare|corpus|pilot|full|refresh)
        ensure_state
        compose run --rm --no-deps -T worker python -m processing.learner_senses "$@" ;;
      publish|disable)
        service=rehearsal
        if [ "$1" = publish ]; then
          for option in "$@"; do
            if [ "$option" = --include-expressions ]; then service=promoter; fi
          done
        fi
        compose run --rm --no-deps -T "$service" python -m processing.learner_senses "$@" ;;
      *) echo 'Usage: ./process.sh senses {compare|corpus|pilot|full --strategy corpus|best|fresh|revised --approve REV|refresh|publish --confirm REV [--include-expressions]|disable --confirm REV}' >&2; exit 2 ;;
    esac
    ;;
  review-check)
    if [ "$#" -eq 0 ]; then
      compose run --rm --no-deps -T rehearsal python -m processing.review_check inspect
      exit 0
    fi
    if [ "$#" -ne 2 ] || [ "$1" != --ask ]; then
      echo 'Usage: ./process.sh review-check [--ask PROVIDER/MODEL]' >&2
      exit 2
    fi
    model=$2
    ensure_state
    receipt=$(compose run --rm --no-deps -T worker python -m processing.review_check preview --model "$model")
    if [ "$receipt" != "-" ]; then
      case "$receipt" in *[!a-f0-9]*) echo 'Invalid preview receipt' >&2; exit 1 ;; esac
      [ "${#receipt}" -eq 64 ] || exit 1
      if [ -t 0 ]; then
        printf 'Type SAVE MEANINGS to add the displayed meanings, or Enter to leave them unchanged > '
        IFS= read -r answer || answer=''
        if [ "$answer" = 'SAVE MEANINGS' ]; then
          compose run --rm --no-deps -T promoter python -m processing.review_check apply --confirm "$receipt"
        else
          echo 'No meanings saved.'
        fi
      else
        echo 'Noninteractive run. No meanings saved.'
      fi
    fi
    compose run --rm --no-deps -T worker python -m processing.review_check inspect --model "$model"
    exec python3 -B scripts/intelligent_review.py intelligent-review batch --inbox --ask "$model"
    ;;
  proofread)
    if [ "${1:-}" != --help ]; then ensure_state; fi
    exec python3 -B scripts/proofread.py "$@"
    ;;
  book-start)
    ensure_state
    python3 -B scripts/proofread.py book-start "$@"
    compose run --rm --no-deps worker python -m processing.cli book-start "$@"
    ;;
  intelligent-review|book-import)
    exec python3 -B scripts/intelligent_review.py "$command" "$@"
    ;;
  intelligent-worker)
    [ "$#" -eq 2 ] && [ "${#1}" -eq 24 ] || exit 2
    case "$1" in *[!a-f0-9]*) exit 2 ;; esac
    case "$2" in
      rehearse)
        compose run --rm --no-deps -T rehearsal python -m processing.intelligent_worker rehearse "$1" ;;
      stage|infer)
        ensure_state
        root=$(sed -n 's/^DATA_ROOT=//p' .env | tail -n 1)
        python3 -B scripts/storage.py check worker
        compose run --rm --no-deps -T -v "$root/admin/intelligent/$1/input:/incoming:ro" worker python -m processing.intelligent_worker "$2" "$1" ;;
      *) exit 2 ;;
    esac
    ;;
  jobs)
    python3 scripts/processing_jobs.py "$@"
    ;;
  logs)
    python3 scripts/processing_logs.py "$@"
    ;;
  build)
    compose build worker
    ensure_state
    python3 -B scripts/reclaim.py maintain --build worker >&2 || echo 'Extended storage maintenance failed. See ./manage.sh storage reclaim plan.' >&2
    ;;
  repair-media)
    setup_media
    ;;
  setup-state|repair-state)
    setup_state
    ;;
  doctor)
    ensure_state
    if ! compose run --rm --no-deps --entrypoint /bin/sh worker -ec \
      'mkdir -p /state/config/opencode /state/data/opencode/log /state/cache/opencode && test -w /state/data/opencode/log'; then
      echo 'OpenCode state is not writable. Run ./process.sh repair-state.' >&2
      exit 1
    fi
    echo 'OpenCode state is writable as the processing user.'
    ;;
  auth)
    ensure_state
    compose run --rm --no-deps --entrypoint opencode worker auth login
    ;;
  antigravity)
    case "${1:-}" in
      install)
        # Older state markers predate the dedicated Google profile.
        state_directory >/dev/null
        setup_state
        ;;
      auth|status|models|version)
        ensure_state
        ;;
      *) echo 'Use ./process.sh antigravity {install|auth|status|models|version}' >&2; exit 2 ;;
    esac
    compose run --rm --no-deps antigravity python -m processing.antigravity "$@"
    ;;
  version)
    ensure_state
    compose run --rm --no-deps --entrypoint opencode worker --version
    ;;
  models)
    ensure_state
    compose run --rm --no-deps --entrypoint opencode worker models "$@"
    ;;
  pos-audit)
    compose run --rm --no-deps rehearsal python -m processing.cli pos-audit "$@"
    ;;
  pos-repair)
    case "${1:-}" in
      plan) compose run --rm --no-deps rehearsal python -m processing.cli pos-repair "$@" ;;
      apply) compose run --rm --no-deps promoter python -m processing.cli pos-repair "$@" ;;
      *) echo "Use ./process.sh pos-repair {plan|apply}" >&2; exit 2 ;;
    esac
    ;;
  background)
    name=${1:-}
    case "$name" in
      ''|*[!a-zA-Z0-9_-]*) echo 'Provide a background job name (letters, digits, _ or -).' >&2; exit 2 ;;
    esac
    shift
    case "${1:-}:${2:-}" in
      book-run:*|book-stress-run:*|book-paronyms-run:*|enrich-run:*|run:*|resolve:*|quality:run|book-reference-review:run|context-meanings:run|identity-audit:run|families:run|paronyms:run|stress:ai-run|constructions:scan|sense-cleanup:suggest|review-ai:run) ;;
      *) echo 'Background jobs support AI analysis commands only.' >&2; exit 2 ;;
    esac
    ensure_state
    compose run --rm --no-deps -d --name "ruslex-ai-$name" worker python -m processing.cli "$@"
    echo "AI job running. Logs survive container removal: ./process.sh logs (list runs), then ./process.sh logs WORKSPACE --follow"
    ;;
  identity-cleanup)
    case "${1:-}" in
      plan) service=rehearsal ;;
      apply|clear) service=promoter ;;
      *) echo "Use ./process.sh identity-cleanup {plan|apply|clear} NAME" >&2; exit 2 ;;
    esac
    compose run --rm --no-deps "$service" python -m processing.cli "$command" "$@"
    ;;
  book-reference-review|context-meanings|identity-audit)
    case "${1:-}" in
      run) ensure_state; service=worker ;;
      plan|status) service=rehearsal ;;
      apply|clear) service=promoter ;;
      *) echo "Use ./process.sh $command {run|plan|status|apply} NAME" >&2; exit 2 ;;
    esac
    compose run --rm --no-deps "$service" python -m processing.cli "$command" "$@"
    ;;
  dictionary-finish)
    if [ "${1:-}" != --confirm ]; then
      echo 'Usage: ./process.sh dictionary-finish --confirm [--model PROVIDER/MODEL] [--workers 1|2|3] [--reuse NAME]' >&2
      exit 2
    fi
    shift
    finish_ai=''
    finish_parallel=2
    finish_previous=''
    while [ "$#" -gt 0 ]; do
      [ "$#" -ge 2 ] || exit 2
      case "$1:$2" in
        --model:*) check_reference_model "$2"; finish_ai=$2 ;;
        --workers:1|--workers:2|--workers:3) finish_parallel=$2 ;;
        --reuse:?*)
          case "$2" in *[!a-zA-Z0-9_-]*) exit 2 ;; esac
          finish_previous=$2 ;;
        *) echo 'Invalid dictionary-finish option.' >&2; exit 2 ;;
      esac
      shift 2
    done
    finish_dictionary "$finish_ai" "$finish_parallel" "$finish_previous"
    ;;
  dictionary-resolve) echo 'Use dictionary-finish --confirm' >&2; exit 2 ;;
  ocr-cleanup)
    ai=yes
    preview=no
    details=''
    model=openai/gpt-6.3-astra
    while [ "$#" -gt 0 ]; do
      case "$1" in
        --preview) preview=yes ;;
        --offline) ai=no ;;
        --details) details=--details ;;
        --model) [ "$#" -gt 1 ] || exit 2; shift; check_reference_model "$1"; model=$1 ;;
        --help) echo 'Usage: ./process.sh ocr-cleanup [--preview] [--offline | --model PROVIDER/MODEL] [--details]'; exit ;;
        *) echo 'See ./process.sh ocr-cleanup --help' >&2; exit 2 ;;
      esac
      shift
    done
    revision=$(compose run --rm --no-deps -T rehearsal python -m processing.ocr_cleanup preview $details)
    if [ "$revision" != "-" ]; then
      case "$revision" in *[!a-f0-9]*) echo 'Invalid cleanup receipt' >&2; exit 1 ;; esac
      [ "${#revision}" -eq 64 ] || exit 1
    fi
    if [ "$ai" = yes ]; then
      ensure_state
      compose run --rm --no-deps -T worker python -m processing.ocr_cleanup advise --revision "$revision" --model "$model" ||
        echo 'AI advice incomplete. Rerun to resume. Only offline repairs are eligible.' >&2
    fi
    if [ "$revision" = "-" ]; then echo 'No automatic changes to save.'; exit 0; fi
    if [ "$preview" = yes ] || [ ! -t 0 ]; then echo 'Preview only. Nothing saved.'; exit 0; fi
    while :; do
      printf 'Type SAVE OCR for the rehearsed changes only, or Enter to stop > '
      IFS= read -r answer || answer=''
      case "$answer" in
        'SAVE OCR') compose run --rm --no-deps -T promoter python -m processing.ocr_cleanup apply --revision "$revision"; break ;;
        '') echo 'No changes saved.'; break ;;
        *) echo 'Confirmation did not match.' ;;
      esac
    done
    ;;
  ocr-audit|book-gaps|dictionary-baseline)
    compose run --rm --no-deps rehearsal python -m processing.cli "$command" "$@"
    ;;
  book-references|book-associate|book-reconcile|russian-cleanup|adverb-repair|dictionary-audit)
    case " $* " in
      *" --confirm "*) service=promoter ;;
      *) service=rehearsal ;;
    esac
    compose run --rm --no-deps "$service" python -m processing.cli "$command" "$@"
    ;;
  workspace-upgrade) compose run --rm --no-deps rehearsal python -m processing.cli workspace-upgrade "$@" ;;
  source-media|book-promote)
    for arg in "$@"; do
      if [ "$arg" = "--confirm" ]; then
        setup_media
        break
      fi
    done
    compose run --rm --no-deps promoter python -m processing.cli "$command" "$@"
    ;;
  maintain)
    name=${1:-}
    case "$name" in ''|*[!a-zA-Z0-9_-]*) echo 'Provide a maintenance audit name.' >&2; exit 2 ;; esac
    shift
    case " $* " in *--max-items*) echo 'Use quality run for limited trials; maintain completes each audit before applying.' >&2; exit 2 ;; esac
    ensure_state
    compose run --rm --no-deps promoter python -m processing.cli pos-repair apply --confirm
    for kind in evidence examples; do
      compose run --rm --no-deps worker python -m processing.cli quality run "$name-$kind" --kind "$kind" "$@"
      compose run --rm --no-deps promoter python -m processing.cli quality apply "$name-$kind" --confirm
    done
    compose run --rm --no-deps promoter python -m processing.cli quality origins "$name-origins" --confirm
    compose run --rm --no-deps worker python -m processing.cli families run "$name-families" "$@"
    compose run --rm --no-deps promoter python -m processing.cli families apply "$name-families" --confirm
    ;;
  quality)
    case "${1:-}" in
      run) ensure_state; compose run --rm --no-deps worker python -m processing.cli quality "$@" ;;
      plan) compose run --rm --no-deps rehearsal python -m processing.cli quality "$@" ;;
      apply|origins) compose run --rm --no-deps promoter python -m processing.cli quality "$@" ;;
      *) echo 'Use ./process.sh quality {run|plan|apply} NAME' >&2; exit 2 ;;
    esac
    ;;
  families)
    case "${1:-}" in
      run) ensure_state; compose run --rm --no-deps worker python -m processing.cli families "$@" ;;
      plan|status) compose run --rm --no-deps -T rehearsal python -m processing.cli families "$@" ;;
      apply) compose run --rm --no-deps promoter python -m processing.cli families "$@" ;;
      *) echo 'Use ./process.sh families {run|plan|status|apply} NAME' >&2; exit 2 ;;
    esac
    ;;
  book-paronyms-run|book-families-run) ensure_state; compose run --rm --no-deps worker python -m processing.cli "$command" "$@" ;;
  book-paronyms-apply|book-families-apply) compose run --rm --no-deps promoter python -m processing.cli "$command" "$@" ;;
  paronyms)
    case "${1:-}" in
      init|stage) compose run --rm --no-deps promoter python -m processing.cli paronyms "$@" ;;
      plan) compose run --rm --no-deps rehearsal python -m processing.cli paronyms "$@" ;;
      stats) compose run --rm --no-deps -T rehearsal python -m processing.cli paronyms "$@" ;;
      status) compose run --rm --no-deps -T rehearsal python -m processing.cli paronyms "$@" ;;
      run) ensure_state; compose run --rm --no-deps worker python -m processing.cli paronyms "$@" ;;
      start|logs)
        operation=$1
        shift
        name=${1:-}
        case "$name" in
          ''|*[!a-zA-Z0-9_-]*) echo 'Provide an audit name (letters, digits, _ or -).' >&2; exit 2 ;;
        esac
        if [ "$operation" = logs ]; then
          shift
          python3 scripts/processing_logs.py "$name" --task paronyms "$@"
        else
          ensure_state
          compose run --rm --no-deps -d --name "ruslex-paronyms-$name" worker python -m processing.cli paronyms run "$@"
          echo "Audit running. Check progress with ./process.sh paronyms status $name"
        fi
        ;;
      *) echo 'Use ./process.sh paronyms {init|run|start|logs|status|stats|plan|stage}' >&2; exit 2 ;;
    esac
    ;;
  sense-cleanup)
    case "${1:-}" in
      plan) compose run --rm --no-deps rehearsal python -m processing.cli sense-cleanup "$@" ;;
      init|recover|stage) compose run --rm --no-deps promoter python -m processing.cli sense-cleanup "$@" ;;
      suggest) ensure_state; compose run --rm --no-deps worker python -m processing.cli sense-cleanup "$@" ;;
      *) echo "Use ./process.sh sense-cleanup {plan|init|recover|suggest|stage}" >&2; exit 2 ;;
    esac
    ;;
  participles)
    case "${1:-}" in
      plan) compose run --rm --no-deps rehearsal python -m processing.cli participles "$@" ;;
      init|backfill) compose run --rm --no-deps promoter python -m processing.cli participles "$@" ;;
      *) echo "Use ./process.sh participles {plan|init|backfill}" >&2; exit 2 ;;
    esac
    ;;
  stress)
    case "${1:-}" in
      init|backfill|ai-apply) compose run --rm --no-deps promoter python -m processing.cli stress "$@" ;;
      plan|diagnose|rehearse|ai-plan|ai-approval-plan) compose run --rm --no-deps rehearsal python -m processing.cli stress "$@" ;;
      ai-run) ensure_state; compose run --rm --no-deps worker python -m processing.cli stress "$@" ;;
      *) echo "Use ./process.sh stress {plan|diagnose|rehearse|init|backfill|ai-run|ai-plan|ai-apply}" >&2; exit 2 ;;
    esac
    ;;
  constructions)
    case "${1:-}" in
      init|apply|stage) compose run --rm --no-deps promoter python -m processing.cli constructions "$@" ;;
      scan) ensure_state; compose run --rm --no-deps worker python -m processing.cli constructions "$@" ;;
      plan|pages) compose run --rm --no-deps rehearsal python -m processing.cli constructions "$@" ;;
      *) echo "Use ./process.sh constructions {init|pages|scan|plan|stage|apply}" >&2; exit 2 ;;
    esac
    ;;
  pronunciation-review)
    case "${1:-}" in
      init|candidates-refresh) compose run --rm --no-deps promoter python -m processing.cli pronunciation-review "$@" ;;
      plan|candidates-plan) compose run --rm --no-deps rehearsal python -m processing.cli pronunciation-review "$@" ;;
      *) echo "Use ./process.sh pronunciation-review {plan|init|candidates-plan|candidates-refresh}" >&2; exit 2 ;;
    esac
    ;;
  abbreviations)
    case "${1:-}" in
      init|categorize) compose run --rm --no-deps promoter python -m processing.cli abbreviations "$@" ;;
      plan|rehearse) compose run --rm --no-deps rehearsal python -m processing.cli abbreviations "$@" ;;
      *) echo "Use ./process.sh abbreviations {plan|rehearse|init|categorize}" >&2; exit 2 ;;
    esac
    ;;
  forms)
    case "${1:-}" in
      init|backfill|stress-init|stress-apply) compose run --rm --no-deps promoter python -m processing.cli forms "$@" ;;
      plan|rehearse|stress-plan|stress-rehearse) compose run --rm --no-deps rehearsal python -m processing.cli forms "$@" ;;
      *) echo "Use ./process.sh forms {plan|rehearse|init|backfill|stress-plan|stress-rehearse|stress-init|stress-apply}" >&2; exit 2 ;;
    esac
    ;;
  book-relations-triage)
    # Read or reclassify saved proposals only; this route has no network
    # access or live DB write permissions.
    compose run --rm --no-deps rehearsal python -m processing.cli "$command" "$@"
    ;;
  book-stress-run)
    ensure_state
    compose run --rm --no-deps worker python -m processing.cli "$command" "$@"
    ;;
  book-stress-suggestions)
    case "${2:-}" in
      --confirm) compose run --rm --no-deps promoter python -m processing.cli "$command" "$@" ;;
      '') compose run --rm --no-deps rehearsal python -m processing.cli "$command" "$@" ;;
      *) echo 'Usage: ./process.sh book-stress-suggestions NAME [--confirm]' >&2; exit 2 ;;
    esac
    ;;
  book-stress-plan)
    compose run --rm --no-deps rehearsal python -m processing.cli "$command" "$@"
    ;;
  book-stress-apply)
    compose run --rm --no-deps promoter python -m processing.cli "$command" "$@"
    ;;
  book-finish)
    # The user must already have checked ./process.sh plan NAME.
    # Each stage is resumable; worker has no live DB write permission.
    name=${1:-}
    confirm=${2:-}
    case "$name" in
      ''|*[!a-zA-Z0-9_-]*) echo 'Provide a workspace name (letters, digits, _ or -).' >&2; exit 2 ;;
    esac
    if [ "$confirm" != "--confirm" ]; then
      echo 'Usage: ./process.sh book-finish NAME --confirm [--model PROVIDER/MODEL] [--workers 1|2|3]' >&2
      echo 'Review ./process.sh plan NAME first.' >&2
      exit 2
    fi
    shift 2
    reference_model=''
    finish_limit=''
    while [ "$#" -gt 0 ]; do
      [ "$#" -ge 2 ] || exit 2
      case "$1:$2" in
        --model:*|--reference-model:*)
          [ -z "$reference_model" ] || exit 2
          check_reference_model "$2"
          reference_model=$2 ;;
        --workers:1|--workers:2|--workers:3)
          [ -z "$finish_limit" ] || exit 2
          finish_limit=$2 ;;
        *) echo 'Use --model PROVIDER/MODEL and/or --workers 1|2|3.' >&2; exit 2 ;;
      esac
      shift 2
    done
    if [ -z "$reference_model" ]; then
      reference_model=${RUSLEX_REFERENCE_MODEL-$(sed -n 's/^RUSLEX_REFERENCE_MODEL=//p' .env | tail -n 1)}
      reference_model=${reference_model:-${RUSLEX_GUIDED_MODEL:-}}
      if [ -n "$reference_model" ]; then check_reference_model "$reference_model"; fi
    fi
    # Do not override the independent models recorded by book-run.
    if [ -n "$finish_limit" ]; then set -- --workers "$finish_limit"; fi
    setup_media
    if [ -n "${RUSLEX_REVIEWED_BOOK:-}" ]; then
      python3 -B scripts/storage.py check promoter
      compose run --rm --no-deps -T -e RUSLEX_REVIEWED_BOOK promoter python -m processing.cli book-promote "$name" --confirm
    else
      compose run --rm --no-deps promoter python -m processing.cli book-promote "$name" --confirm
    fi
    ensure_state
    compose run --rm --no-deps promoter python -m processing.cli book-reconcile-new "$name" --associate-only --confirm
    compose run --rm --no-deps worker python -m processing.cli book-stress-run "$name" "$@"
    compose run --rm --no-deps promoter python -m processing.cli book-stress-apply "$name" --confirm
    compose run --rm --no-deps worker python -m processing.cli book-families-run "$name" "$@"
    compose run --rm --no-deps promoter python -m processing.cli book-families-apply "$name" --confirm
    compose run --rm --no-deps worker python -m processing.cli book-paronyms-run "$name" "$@"
    compose run --rm --no-deps promoter python -m processing.cli book-paronyms-apply "$name" --confirm
    if [ -n "$reference_model" ]; then
      compose run --rm --no-deps worker python -m processing.cli identity-audit run "$name" --scope imported --model "$reference_model" "$@"
      compose run --rm --no-deps promoter python -m processing.cli identity-audit apply "$name" --scope imported --confirm
    else
      echo 'Offline reference scan only. Name and passage checks require --model or RUSLEX_REFERENCE_MODEL.'
    fi
    compose run --rm --no-deps promoter python -m processing.cli book-reconcile-new "$name" --confirm
    if [ -n "$reference_model" ]; then
      compose run --rm --no-deps worker python -m processing.cli book-reference-review run "$name" --review-import --model "$reference_model" "$@"
      compose run --rm --no-deps promoter python -m processing.cli book-reference-review apply "$name" --review-import --confirm
      compose run --rm --no-deps worker python -m processing.cli identity-audit run "$name" --scope imported-gaps --model "$reference_model" "$@"
      compose run --rm --no-deps promoter python -m processing.cli identity-audit apply "$name" --scope imported-gaps --confirm
    fi
    if [ -n "${RUSLEX_REVIEWED_BOOK:-}" ]; then
      refresh_learner_senses "${2:-2}"
      echo "Imported book. Preparing the separate inbox review."
      exit 0
    fi
    finish_dictionary "$reference_model" "${2:-2}" "" "$name"
    refresh_learner_senses "${2:-2}"
    echo 'Book finish succeeded. Full audit saved in /work/audits/dictionary-review/latest.json.'
    ;;
  book-aftercare)
    compose run --rm --no-deps promoter python -m processing.cli "$command" "$@"
    ;;
  promote)
    compose run --rm --no-deps promoter python -m processing.cli promote "$@"
    ;;
  help|-h|--help)
    echo "benchmark [--wait] [--workers 1|2] [--samples N] [--codex|--login|--live|--tune|--tune-wide|--tune-high [--resume-rebuild PILOT_REVISION]]"
    echo 'jobs [--json | --watch-rebuild]  List jobs or follow an older running sense rebuild in Processing'
    echo 'senses {compare|corpus|pilot|full --strategy corpus|best|fresh|revised --approve REV|refresh|publish --confirm REV [--include-expressions]|disable --confirm REV}'
    echo 'review-check [--ask PROVIDER/MODEL]  Check coverage and past decisions, optionally prepare a second pass'
    echo 'proofread [PDF_PACK.zip] [--sample | --preview] [--details] [--workers 1|2] [--model PROVIDER/MODEL]'
    echo 'ocr-cleanup [--preview] [--offline | --model PROVIDER/MODEL] [--details]'
    echo 'intelligent-review [run|batch|list|status|show|select|apply|ask|resume|rebuild|promote|corrections|correct] --help'
    echo 'book-import OCR --title TITLE --model PROVIDER/MODEL [--workers 1|2|3] [--guided]'
    echo 'book-finish NAME --confirm [--model PROVIDER/MODEL] [--workers 1|2|3]'
    echo 'Server workflow: dictionary-finish --confirm [--reuse NAME] [--model PROVIDER/MODEL] [--workers 1|2|3]'
    ensure_state
    compose run --rm --no-deps worker python -m processing.cli --help
    ;;
  *)
    ensure_state
    compose run --rm --no-deps worker python -m processing.cli "$command" "$@"
    ;;
esac
