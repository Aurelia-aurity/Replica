import 'dart:async';
import 'dart:math';

import 'package:flutter/foundation.dart';

import '../profile/style_profile_models.dart';
import '../services/backend_service.dart';
import 'record_deletion.dart';
import 'record_models.dart';
import 'record_review.dart';
import 'record_service.dart';
import 'text_analysis.dart';

class RecordController extends ChangeNotifier {
  RecordController(
    this.service, {
    this.pollInterval = const Duration(seconds: 5),
    this.analyze = analyzeTextRecord,
    this.onAccountDeleted,
  });
  final RecordService service;

  /// Ends the session of an account whose deletion completed while no
  /// deletion sheet was open (for example a job that finished after the user
  /// closed the sheet). Called at most once.
  final VoidCallback? onAccountDeleted;
  bool _accountDeletionReported = false;

  /// Base delay between status checks while a record is still being processed.
  final Duration pollInterval;
  final Future<TextAnalysis> Function(RecordFile file) analyze;
  List<RecordEntry> entries = [];
  final reviewDrafts = <String, RecordReviewDraft>{};
  final deletions = <String, RecordDeletionController>{};
  String? deletionLoadError;
  RecordDeletionController deletionFor(
    String recordId, {
    bool account = false,
  }) {
    final key = account ? '#account' : recordId;
    return deletions.putIfAbsent(key, () {
      final controller = RecordDeletionController(
        service: service,
        targetId: key,
        account: account,
      );
      controller.addListener(_deletionChanged);
      return controller;
    });
  }

  void _deletionChanged() {
    if (_disposed) return;
    for (final controller in deletions.values) {
      if (controller.job == null && !controller.complete) continue;
      if (controller.account && controller.complete) {
        clearLocalData();
        // An open sheet reports completion when the user closes it.
        if (!controller.presented &&
            !controller.reported &&
            !_accountDeletionReported) {
          _accountDeletionReported = true;
          onAccountDeleted?.call();
        }
      }
      if (!controller.account) {
        entries.removeWhere((entry) => entry.id == controller.targetId);
        if (controller.complete) reviewDrafts.remove(controller.targetId);
      }
    }
    _changed();
  }

  /// Drops everything this session holds about the user's records: the list,
  /// unsent transcript edits, the picked file and the parsed speaker names.
  void clearLocalData() {
    // Detach progress callbacks before stopping the session-owned transfer.
    attempt?.onProgress = null;
    attempt?.cancelToken.cancel();
    entries.clear();
    reviewDrafts.clear();
    selected = null;
    // Invalidates an analysis still reading the file so its late result
    // cannot bring the speaker names back.
    _resetAnalysis();
    attempt = null;
    consent = false;
  }

  Future<void> syncDeletionJobs() async {
    deletionLoadError = null;
    try {
      final jobs = await service.deletionJobs();
      if (_disposed) return;
      final byId = {for (final job in jobs) job.id: job};
      for (final job in jobs.where(
        (j) => j.targetType == 'record' || j.targetType == 'account',
      )) {
        final controller = deletionFor(
          job.targetId,
          account: job.targetType == 'account',
        );
        if (!controller.busy) {
          controller.job = job;
          // A job taken over by a `persona` or `account` job shows which,
          // and follows how that job is doing.
          final parent = byId[job.parentJobId];
          controller.parentJob = parent;
          controller.parentType = parent?.targetType;
          // An open sheet must show the newer state it now holds.
          if (controller.presented) controller.changed();
        }
      }
      _deletionChanged();
    } catch (_) {
      deletionLoadError = '삭제 요청 목록을 불러오지 못했어요. 새로고침해 주세요.';
    }
    _changed();
  }

  bool loading = false;
  String? listError;
  RecordFile? selected;
  String? selectionError;
  bool consent = false;
  bool uploading = false;
  bool cancelling = false;
  String? uploadError;
  String? uploadNotice;
  bool uploadRetryAllowed = true;
  bool uploadSucceeded = false;

  /// The server refused an audio reservation with 422
  /// `AUDIO_RECORD_UNAVAILABLE` (production takes no audio records). Kept
  /// while this controller lives, so the upload screen stops offering audio
  /// rather than letting every audio file be refused the same way.
  bool audioUnavailable = false;
  RecordUpload? attempt;
  final retrying = <String>{};
  String? actionError;
  bool _disposed = false;

  // SC-04: what the picked text file turned out to be, and who is chosen.
  TextAnalysis? analysis;
  bool analyzing = false;
  String? analysisError;
  String? targetSpeaker;
  String? providerSpeaker;

  /// The server refused the speakers after the upload (422 `SPEAKER_*`) and
  /// [analysis] now holds the speakers it found: choose again and only
  /// `/uploaded` is called, without sending the file again.
  bool speakerRecovery = false;
  Future<void>? _analysis;
  int _analysisToken = 0;

  void _changed() {
    if (!_disposed) notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    stopPolling();
    for (final deletion in deletions.values) {
      deletion.removeListener(_deletionChanged);
      deletion.dispose();
    }
    clearLocalData();
    super.dispose();
  }

  void _apply(List<RecordEntry> result) {
    entries = result.where((e) => e.status != RecordStatus.deleting).toList()
      ..sort((a, b) {
        final date = b.createdAt.compareTo(a.createdAt);
        return date != 0 ? date : b.id.compareTo(a.id);
      });
  }

  Future<void> refresh() async {
    if (loading) return;
    loading = true;
    listError = null;
    _changed();
    try {
      final result = await service.list();
      if (_disposed) return;
      _apply(result);
      await syncDeletionJobs();
    } catch (_) {
      listError = '기록을 불러오지 못했어요. 다시 시도해 주세요.';
    } finally {
      loading = false;
      _changed();
      _schedulePoll();
    }
  }

  // --- Status polling -------------------------------------------------------

  Timer? _pollTimer;
  bool _pollEnabled = false;
  int _pollFailures = 0;

  /// True while some record is uploading, being transcribed or being reflected.
  bool get hasPending => entries.any((e) => e.inProgress);

  /// Starts quiet status checks while records are being processed. The list
  /// screen turns this on while it is visible and off when it goes away.
  void startPolling() {
    _pollEnabled = true;
    _schedulePoll();
  }

  void stopPolling() {
    _pollEnabled = false;
    _pollTimer?.cancel();
    _pollTimer = null;
  }

  void _schedulePoll() {
    _pollTimer?.cancel();
    _pollTimer = null;
    if (!_pollEnabled || _disposed || !hasPending) return;
    // Back off after failures: 1x, 2x, 4x … up to 8x the base interval.
    final factor = 1 << min(_pollFailures, 3);
    _pollTimer = Timer(pollInterval * factor, _poll);
  }

  Future<void> _poll() async {
    if (_disposed || !_pollEnabled) return;
    if (loading || uploading) return _schedulePoll();
    try {
      final result = await service.list();
      if (_disposed) return;
      _apply(result);
      _pollFailures = 0;
      _changed();
    } on BackendFailure catch (failure) {
      // A dead session is handled by the session layer; stop asking.
      if (failure.kind == BackendFailureKind.unauthenticated ||
          failure.kind == BackendFailureKind.staleSession) {
        return stopPolling();
      }
      _pollFailures++;
    } catch (_) {
      _pollFailures++;
    }
    _schedulePoll();
  }

  // --- Selection and analysis ----------------------------------------------

  /// The upload screen was left. A failed attempt the same record can never
  /// recover from (retry disabled) is cleaned up now rather than when the next
  /// upload starts, so the reservation does not stay `uploading`. A record
  /// waiting for its speakers is kept: it continues from the list.
  void leaveUpload() {
    final left = attempt;
    if (left == null ||
        uploading ||
        uploadSucceeded ||
        uploadRetryAllowed ||
        speakerRecovery ||
        !left.reservationRequested) {
      return;
    }
    attempt = null;
    // The deletion card shows whether the request was made, is in progress
    // or failed.
    unawaited(_discardQuietly(left));
    _changed();
  }

  void beginSelection() {
    if (uploading) return;
    // A failed attempt that is abandoned must not leave a reservation behind.
    final abandoned = attempt;
    if (abandoned != null &&
        !uploadSucceeded &&
        abandoned.reservationRequested) {
      unawaited(_discardQuietly(abandoned));
    }
    selected = null;
    consent = false;
    attempt = null;
    uploadError = null;
    uploadNotice = null;
    uploadRetryAllowed = true;
    selectionError = null;
    uploadSucceeded = false;
    _resetAnalysis();
    _changed();
  }

  void _resetAnalysis() {
    _analysisToken++;
    analysis = null;
    analyzing = false;
    analysisError = null;
    targetSpeaker = null;
    providerSpeaker = null;
    speakerRecovery = false;
    _analysis = null;
  }

  void select(RecordFile file) {
    if (uploading || attempt != null) return;
    selectionError = audioUnavailable && file.kind == RecordKind.audio
        ? '지금은 음성 기록을 올릴 수 없어요. 텍스트 기록(.txt)을 골라 주세요.'
        : service.policy.validate(file);
    selected = selectionError == null ? file : null;
    consent = false;
    uploadError = null;
    uploadNotice = null;
    _resetAnalysis();
    if (selected != null && file.kind == RecordKind.text) {
      final token = _analysisToken;
      analyzing = true;
      _analysis = _analyze(file, token);
    }
    _changed();
  }

  Future<void> _analyze(RecordFile file, int token) async {
    TextAnalysis? result;
    Object? failure;
    try {
      result = await analyze(file);
    } catch (error) {
      failure = error;
    }
    if (_disposed || token != _analysisToken) return;
    analyzing = false;
    if (failure == null) {
      analysis = result;
    } else {
      // The server would refuse a text it cannot read, so it is not sent:
      // the reservation would be left behind for nothing.
      analysis = null;
      analysisError = switch (failure) {
        TextNotUtf8() =>
          'UTF-8로 저장된 텍스트 파일만 올릴 수 있어요. 파일을 UTF-8로 다시 저장한 뒤 선택해 주세요.',
        TextRefused(reason: TextRefusal.blank) =>
          '내용이 없는 파일은 올릴 수 없어요. 다른 파일을 골라 주세요.',
        TextRefused(reason: TextRefusal.nameTooLong) =>
          '이름이 $maxSpeakerName자를 넘는 화자가 있는 대화는 올릴 수 없어요. 다른 파일을 골라 주세요.',
        TextRefused(reason: TextRefusal.tooManySpeakers) =>
          '화자가 ${formatCount(maxSpeakers)}명을 넘는 대화는 올릴 수 없어요. 다른 파일을 골라 주세요.',
        TextRefused(reason: TextRefusal.noMessages) =>
          '카카오톡 대화 파일이지만 대화 내용이 없어요. 다른 파일을 골라 주세요.',
        _ => '파일을 읽지 못했어요. 파일을 다시 선택해 주세요.',
      };
    }
    _changed();
  }

  /// The picked text cannot be uploaded: not UTF-8, unreadable, or content
  /// the server would refuse (see [TextRefusal]).
  bool get textUnreadable => analysisError != null;

  bool get needsSpeakers => analysis?.needsSpeakerSelection ?? false;
  bool get needsProvider => analysis?.needsProviderSelection ?? false;
  bool get singleSpeaker => analysis?.singleSpeaker ?? false;

  /// Speakers can be chosen before the upload starts, and again when the
  /// server asks for it.
  bool get _speakersLocked =>
      uploading || (attempt != null && !speakerRecovery);

  void selectTarget(String? name) {
    if (_speakersLocked || name == providerSpeaker) return;
    targetSpeaker = name;
    _changed();
  }

  void selectProvider(String? name) {
    if (_speakersLocked || !needsProvider) return;
    if (name == targetSpeaker) return;
    providerSpeaker = name;
    _changed();
  }

  void setConsent(bool value) {
    if (uploading || attempt != null) return;
    consent = value;
    _changed();
  }

  bool get canUpload =>
      selected != null &&
      consent &&
      !uploading &&
      !analyzing &&
      !textUnreadable &&
      !uploadSucceeded &&
      uploadRetryAllowed &&
      (!needsSpeakers ||
          (targetSpeaker != null &&
              (!needsProvider || providerSpeaker != null)));

  /// Cancelling is possible until the file is fully transferred, except
  /// while `/uploaded` is asked whether an earlier transfer stored it: that
  /// answer can finish the record, and a finished record is kept.
  bool get canCancelUpload =>
      uploading &&
      !cancelling &&
      !(attempt?.confirming ?? false) &&
      (attempt?.stage == UploadStage.reserve ||
          attempt?.stage == UploadStage.transfer);

  /// The upload finished, but the record was already confirmed with other
  /// speakers than the ones chosen here (for example on another device).
  bool get speakerConflict =>
      uploadSucceeded && (attempt?.speakerConflict ?? false);

  /// Says which speakers the record keeps when [speakerConflict].
  String? get speakerConflictMessage {
    if (!speakerConflict) return null;
    final stored = attempt?.storedSpeakers;
    final target = stored?.target;
    final provider = stored?.provider;
    final kept = target == null
        ? ''
        : '(대화 상대: $target${provider == null ? '' : ', 제공자: $provider'})';
    return '이 기록은 이미 다른 화자로 확정됐어요$kept. '
        '고른 화자로는 바꿀 수 없어요. 바꾸려면 기록 목록에서 이 기록을 삭제한 뒤 새로 올려 주세요.';
  }

  Future<void> send() async {
    // Let the speaker lookup of the just-picked file finish first.
    if (_analysis != null) await _analysis;
    if (_disposed || !canUpload) return;
    final validation = service.policy.validate(selected!);
    if (validation != null) {
      selectionError = validation;
      _changed();
      return;
    }
    final retried = attempt;
    if (speakerRecovery && retried != null) {
      // Sent with the next `/uploaded`; null clears what was reserved.
      retried.targetSpeaker = needsSpeakers ? targetSpeaker : null;
      retried.providerSpeaker = needsProvider ? providerSpeaker : null;
      retried.speakersChanged = true;
      speakerRecovery = false;
    }
    final current = attempt ??= RecordUpload(
      file: selected!,
      consentAt: DateTime.now(),
      consentVersion: service.policy.consentVersion,
      targetSpeaker: needsSpeakers ? targetSpeaker : null,
      // A one-speaker file sends the confirmed speaker alone.
      providerSpeaker: needsProvider ? providerSpeaker : null,
    );
    current.onProgress = _changed;
    uploading = true;
    uploadError = null;
    uploadNotice = null;
    _changed();
    try {
      await _runUpload(current);
      if (_disposed) return;
      uploadSucceeded = true;
      // The record was finished before the cancel could stop it (for example
      // by another request). A finished record is kept, so say so instead of
      // a plain success or a cancel that did not happen.
      if ((attempt ?? current).cancelToken.isCancelled) {
        uploadNotice = [
          '취소하기 전에 업로드가 끝나 기록이 저장됐어요. 필요 없으면 기록 목록에서 삭제해 주세요.',
          ?uploadNotice,
        ].join(' ');
      }
      await refresh();
    } on UploadCancelled {
      if (_disposed) return;
      // A mismatch may have replaced the attempt with a new record.
      await _afterCancel(attempt ?? current);
    } catch (error) {
      if (_disposed) return;
      final latest = attempt ?? current;
      if (latest.cancelToken.isCancelled) {
        await _afterCancel(latest);
      } else if (error is BackendFailure && isSpeakerFailure(error)) {
        _askSpeakersAgain(error);
      } else if (error is BackendFailure && _consentInFuture(error)) {
        _askConsentAgain();
      } else if (error is BackendFailure &&
          error.code == audioRecordUnavailableCode) {
        _refuseAudio(latest);
      } else {
        uploadRetryAllowed = error is! BackendFailure || error.retryable;
        uploadError = _uploadMessage(error);
        // The server kept the record it could not process: the list shows it
        // as failed.
        if (error is BackendFailure && error.code == 'RECORD_FAILED') {
          await refresh();
        }
      }
    } finally {
      current.onProgress = null;
      attempt?.onProgress = null;
      uploading = false;
      cancelling = false;
      _changed();
    }
  }

  /// Runs the upload and the recoveries that need no new choice from the user.
  ///
  /// - 422 `SPEAKER_NOT_ALLOWED`: the server needs no value there (not a chat,
  ///   or one speaker and no provider), so the value is cleared with `null`
  ///   and `/uploaded` is called again once.
  /// - 409 `UPLOAD_SIZE_MISMATCH`: a stored original of another size cannot be
  ///   replaced under the same record, so the record is deleted and, if the
  ///   file on the device is still the reserved size, the same file, consent
  ///   and speakers are sent once more as a new record. Otherwise the user
  ///   picks the file again.
  Future<void> _runUpload(RecordUpload first) async {
    var current = first;
    var restarted = false;
    var cleared = false;
    // The record replaced after a size mismatch, whose deletion was requested.
    String? replaced;
    while (true) {
      BackendFailure refused;
      try {
        await service.upload(current, _changed);
        if (replaced != null) {
          // The deletion card may have a newer state by now.
          uploadNotice =
              '저장된 원본의 크기가 달라 새 기록으로 다시 올렸어요. '
              '${_replacedDeletion(deletions[replaced]?.job)}';
        }
        return;
      } on BackendFailure catch (failure) {
        if (current.cancelToken.isCancelled) rethrow;
        refused = failure;
      }
      if (refused.code == 'SPEAKER_NOT_ALLOWED' && !cleared) {
        cleared = true;
        if (refused.field != 'provider_speaker') current.targetSpeaker = null;
        current.providerSpeaker = null;
        current.speakersChanged = true;
        continue;
      }
      if (refused.code != 'UPLOAD_SIZE_MISMATCH') throw refused;
      // A failed delete request keeps the attempt, so retrying asks again.
      // `202` only creates the deletion job; it is not a finished deletion.
      final job = await _discardUpload(current);
      if (_disposed) return;
      final unchanged = !restarted && await _hasReservedSize(current.file);
      if (_disposed) return;
      if (!unchanged) {
        // Its deletion is requested (see the deletion card); picking the file
        // again starts a new record.
        attempt = null;
        throw BackendFailure(
          BackendFailureKind.generic,
          code: restarted ? 'UPLOAD_SIZE_MISMATCH' : 'FILE_CHANGED',
        );
      }
      restarted = true;
      replaced = current.id;
      current = current.restart()..onProgress = _changed;
      attempt = current;
      uploadNotice =
          '저장된 원본의 크기가 달라 새 기록으로 다시 올리고 있어요. '
          '${_replacedDeletion(job)}';
      _changed();
    }
  }

  /// How far deleting the replaced record has got. Only a `completed` job with
  /// no remaining steps is a finished deletion.
  String _replacedDeletion(DeletionJob? job) => job == null
      ? '이전 임시 기록의 삭제 상태는 확인하지 못했어요. 기록 목록에서 확인해 주세요.'
      : job.complete
      ? '이전 임시 기록은 삭제했어요.'
      : job.failed
      ? '이전 임시 기록의 일부 자료를 지우지 못했어요. 기록 목록에서 삭제 상태를 확인해 주세요.'
      : '이전 임시 기록은 삭제를 요청했고 진행 중이에요. 기록 목록에서 상태를 확인할 수 있어요.';

  /// 422 `INVALID_INPUT` on `consent_at`: the server saw the consent time in
  /// its future, so the device clock runs ahead of it.
  bool _consentInFuture(BackendFailure failure) =>
      failure.code == 'INVALID_INPUT' && failure.field == 'consent_at';

  /// The reservation was refused before any record existed (a later
  /// reservation of the same record reuses a consent time already accepted),
  /// so the attempt is dropped. After fixing the clock the user consents
  /// again and the same file goes up with the new consent time.
  void _askConsentAgain() {
    attempt = null;
    consent = false;
    uploadRetryAllowed = true;
    uploadError = '기기의 날짜·시간이 서버와 맞지 않아 올리지 못했어요. 휴대폰 설정에서 날짜와 시간을 자동으로 맞춘 뒤, 기록 이용 동의를 다시 체크하고 올려 주세요.';
  }

  /// 422 `AUDIO_RECORD_UNAVAILABLE`: the server takes no audio records, so a
  /// text record is asked for instead and audio is no longer offered
  /// ([audioUnavailable]).
  ///
  /// A first reservation refused this way made no record and sent nothing
  /// ([RecordUpload.reservationRequested] is false again), so the attempt,
  /// the audio file and its consent are dropped. When the same record had
  /// been reserved before, that record may remain: the attempt is kept, as
  /// for other refusals, so '새 파일로 시작' or leaving the screen deletes it.
  void _refuseAudio(RecordUpload refused) {
    audioUnavailable = true;
    if (refused.reservationRequested) {
      uploadRetryAllowed = false;
      uploadError = '지금은 음성 기록을 올릴 수 없어요. ‘새 파일로 시작’을 누른 뒤 텍스트 기록(.txt)을 골라 올려 주세요. 올리던 임시 기록은 새 파일로 시작하거나 이 화면을 나가면 삭제를 요청해요.';
      return;
    }
    attempt = null;
    selected = null;
    consent = false;
    uploadRetryAllowed = true;
    uploadError =
        '지금은 음성 기록을 올릴 수 없어요. 음성 파일은 서버로 보내지 않았어요. 텍스트 기록(.txt)을 골라 올려 주세요.';
  }

  /// Shows the speakers the server found in the file so the user can choose
  /// again. Choices the server's list no longer has are cleared; a lone
  /// speaker still needs the user's own tap.
  void _askSpeakersAgain(BackendFailure failure) {
    final names = failure.speakers ?? const <String>[];
    _analysisToken++;
    _analysis = null;
    analyzing = false;
    analysisError = null;
    analysis = TextAnalysis.fromServer(names);
    if (!names.contains(targetSpeaker)) targetSpeaker = null;
    if (!needsProvider || !names.contains(providerSpeaker)) {
      providerSpeaker = null;
    }
    speakerRecovery = true;
    uploadRetryAllowed = true;
    uploadError = names.isEmpty
        ? '화자 확인이 필요해요. 다시 시도해 주세요. 파일은 다시 올리지 않아요.'
        : '서버가 파일에서 확인한 화자로 다시 골라 주세요. 파일은 다시 올리지 않아요.';
  }

  /// Whether the picked file still has the size it was reserved with.
  Future<bool> _hasReservedSize(RecordFile file) async {
    try {
      var size = 0;
      await for (final chunk in file.openRead()) {
        size += chunk.length;
        if (size > file.sizeBytes) return false;
      }
      return size == file.sizeBytes;
    } catch (_) {
      return false;
    }
  }

  /// Says why the upload stopped, without exposing raw server text.
  String _uploadMessage(Object error) {
    if (error is BackendFailure) {
      if (error.code == 'FILE_CHANGED') {
        return '올리는 도중 파일이 바뀌었어요. 파일을 다시 선택해 주세요.';
      }
      if (error.code == 'UPLOAD_SIZE_MISMATCH') {
        return '저장된 원본의 크기가 맞지 않아 올리지 못했어요. 파일을 다시 선택해 주세요.';
      }
      // Without `field` the file's content was refused (unreadable text, a
      // speaker name over 100 characters, too many speakers, no messages, an
      // audio format mismatch). The same record cannot be fixed.
      if (error.code == 'INVALID_INPUT' && error.field == null) {
        return '파일 내용을 처리하지 못했어요. 파일을 확인한 뒤 ‘새 파일로 시작’으로 다시 올려 주세요. 올리던 임시 기록은 새 파일로 시작하거나 이 화면을 나가면 삭제를 요청하고, 진행 상태는 기록 목록에서 볼 수 있어요.';
      }
      if (error.code == 'NOT_FOUND') {
        return '기록을 찾을 수 없어요. 이미 삭제됐을 수 있어요. 기록 목록을 확인한 뒤 새 파일로 다시 올려 주세요.';
      }
      if (error.code == 'RECORD_DELETING') {
        return '이 기록은 삭제되고 있어요. 새 파일로 다시 올려 주세요.';
      }
      if (error.code == accountDeletingCode) {
        return '계정 삭제가 진행 중이라 새 기록을 올릴 수 없어요.';
      }
      if (error.code == 'RECORD_FAILED') {
        return '서버에서 이 기록을 처리하지 못했어요. 기록 목록에서 상태를 확인하거나 새 파일로 다시 올려 주세요.';
      }
      if (error.kind == BackendFailureKind.forbidden) {
        return '이 기록을 올릴 권한이 없어요.';
      }
      if (error.kind == BackendFailureKind.network) {
        return '네트워크 연결이 불안정해요. 같은 기록으로 다시 시도할 수 있어요.';
      }
      if (!error.retryable) {
        return '업로드 상태를 확인할 수 없어요. 목록을 새로고침해 주세요.';
      }
    }
    return '업로드하지 못했어요. 같은 기록으로 다시 시도할 수 있어요.';
  }

  Future<DeletionJob?> _discardUpload(RecordUpload upload) async {
    try {
      final job = await service.discardUpload(upload);
      if (_disposed || job == null) return null;
      if (job.targetType != 'record' || job.targetId != upload.id) {
        throw StateError('Deletion target mismatch');
      }
      final deletion = deletionFor(upload.id);
      deletion.label = upload.file.name;
      deletion.job = job;
      deletion.error = null;
      deletion.changed();
      return job;
    } catch (_) {
      if (!_disposed) {
        final deletion = deletionFor(upload.id);
        deletion.label = upload.file.name;
        deletion.error = '임시 기록의 삭제 상태를 확인하지 못했어요. 다시 확인해 주세요.';
        deletion.changed();
      }
      rethrow;
    }
  }

  Future<void> _discardQuietly(RecordUpload old) async {
    try {
      await _discardUpload(old);
    } catch (_) {
      /* The deletion card retains the error for the user to check. */
    }
  }

  /// Stops the running upload and requests cleanup. The picked file stays so
  /// the user can upload again after confirming consent.
  void cancelUpload() {
    final current = attempt;
    if (!canCancelUpload || current == null) return;
    cancelling = true;
    current.cancelToken.cancel();
    _changed();
  }

  Future<void> _afterCancel(RecordUpload current) async {
    uploadNotice = '업로드를 취소했어요. 임시 기록을 정리하고 있어요.';
    try {
      final job = await _discardUpload(current);
      if (_disposed) return;
      uploadNotice = job == null
          ? '업로드를 취소했어요.'
          : job.complete
          ? '업로드를 취소하고 임시 기록을 삭제했어요.'
          : job.failed
          ? '업로드를 취소했지만 일부 자료를 삭제하지 못했어요. 기록 목록에서 삭제 상태를 확인해 주세요.'
          : '업로드를 취소했어요. 임시 기록 삭제가 진행 중이에요. 기록 목록에서 상태를 확인할 수 있어요.';
    } catch (_) {
      if (_disposed) return;
      uploadNotice = '업로드를 취소했어요. 서버에 남은 임시 기록이 있으면 기록 목록에서 확인해 주세요.';
    }
    if (_disposed) return;
    attempt = null;
    consent = false;
    uploadError = null;
    uploadRetryAllowed = true;
  }

  /// A reflection request is being sent ([requestReflection]).
  bool requestingReflection = false;

  /// `operation_id` of a reflection request whose answer was lost; reused by
  /// its retry so it never starts a second job.
  String? _reflectionOperation;

  /// Asks the server to reflect the partner's confirmed records again after a
  /// failed reflection, then reloads the list. One request covers every
  /// record of the partner. Returns what to tell the user.
  Future<String> requestReflection() async {
    if (!service.canRequestReflection || requestingReflection) {
      return '반영을 다시 요청할 수 없어요.';
    }
    requestingReflection = true;
    _changed();
    final operationId = _reflectionOperation ??= newOperationId();
    String message;
    try {
      final status = await service.requestReflection(operationId: operationId);
      _reflectionOperation = null;
      // A 200 answer may carry an existing job rather than a new one. The
      // server starts no new job while the latest analysis of the current
      // records succeeded: a record still failed then had all its lines left
      // out of it, and asking again does not change that.
      message = switch (status) {
        AnalysisStatus.running => '반영을 다시 진행하고 있어요. 끝나면 ‘반영됨’으로 바뀌어요.',
        AnalysisStatus.succeeded => '최근 분석은 이미 끝났어요. 그래도 ‘반영 실패’인 기록은 분석에서 문장이 모두 빠진 것이라, 다시 요청해도 바뀌지 않아요.',
        AnalysisStatus.unknown => '이전 반영 결과를 아직 확인하고 있어요. 잠시 후 다시 시도해 주세요.',
        AnalysisStatus.failed => '이전 요청이 실패로 끝났어요. 한 번 더 다시 요청해 주세요.',
      };
    } catch (error) {
      // Only an unanswered request may have started a job on the server.
      if (!(error is BackendFailure &&
          error.kind == BackendFailureKind.network)) {
        _reflectionOperation = null;
      }
      message = switch (error) {
        BackendFailure(code: 'INVALID_INPUT') => '확정된 기록이 없어 다시 요청할 수 없어요.',
        // The server is not set up to take analysis requests.
        BackendFailure(code: 'ANALYSIS_UNAVAILABLE') => '지금은 반영을 다시 요청할 수 없어요.',
        BackendFailure(code: 'NOT_FOUND') => '대화 상대를 찾을 수 없어요.',
        BackendFailure(kind: BackendFailureKind.network) =>
          '네트워크 연결이 불안정해요. 다시 시도해 주세요.',
        _ => '반영을 다시 요청하지 못했어요. 잠시 후 다시 시도해 주세요.',
      };
    } finally {
      requestingReflection = false;
      _changed();
    }
    // The list shows where the reflection now stands, whatever the answer.
    if (!_disposed) await refresh();
    return message;
  }

  Future<void> retry(RecordEntry entry) async {
    if (!service.canRetryProcessing || !retrying.add(entry.id)) return;
    actionError = null;
    _changed();
    try {
      await service.retryProcessing(entry.id);
      if (!_disposed) await refresh();
    } catch (_) {
      actionError = '다시 요청하지 못했어요. 잠시 후 다시 시도해 주세요.';
    } finally {
      retrying.remove(entry.id);
      _changed();
    }
  }
}
