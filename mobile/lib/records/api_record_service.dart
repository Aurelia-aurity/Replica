import 'dart:async';
import 'dart:convert';

import 'package:http/http.dart' as http;

import '../auth/auth_service.dart';
import '../profile/style_profile_models.dart';
import '../services/backend_service.dart';
import 'record_deletion.dart';
import 'record_models.dart';
import 'record_playback.dart';
import 'record_review.dart';
import 'record_service.dart';

/// Sends one original file, normally to the signed upload of the record's
/// latest reservation (`upload.uploadTarget`). Report progress with
/// `upload.reportProgress`, stop with `UploadCancelled` once
/// `upload.cancelToken` is cancelled, and raise [RecordStorageRejected] when
/// Storage refuses the request. See `HttpRecordFileTransport`.
abstract class RecordFileTransport {
  Future<void> ensureUploaded(RecordUpload upload);
}

/// Storage refused the transfer (for example an expired or rejected
/// signature). Storage is not the backend: this never ends the session, and
/// the record is reserved again for a new signature.
class RecordStorageRejected implements Exception {
  const RecordStorageRejected(this.statusCode);
  final int statusCode;
  @override
  String toString() => 'RecordStorageRejected($statusCode)';
}

/// Authenticated access to the backend for the optional hooks below.
abstract interface class RecordApiClient {
  Future<http.Response> send(
    String method,
    String path, {
    Map<String, String>? query,
    Map<String, Object>? body,
  });
}

/// Capabilities the contract does not define yet. Each stays disabled (and
/// its button hidden or inert) until the app and backend agree on the
/// request; the agreed request is then plugged in here, not guessed in the app.
class RecordApiExtensions {
  const RecordApiExtensions({this.retryProcessing, this.originalAudio});

  /// Asks the server to run speech recognition again for a failed record.
  final Future<void> Function(RecordApiClient api, String recordId)?
  retryProcessing;

  /// Resolves where the original audio of a record can be streamed from.
  final Future<RecordAudioSource> Function(
    RecordApiClient api,
    String recordId,
  )?
  originalAudio;
}

/// Adapter for the app-backend records contract. `AuthGate` uses it for a
/// partner's records after a real login, and without a partner ([personaId]
/// null) for what belongs to the account alone: its deletion and deletion
/// jobs. Previews keep the synthetic service.
/// No invented file endpoint, bucket path, persona ID or server size limit.
class ApiRecordService extends RecordService implements RecordApiClient {
  ApiRecordService({
    required this.client,
    required this.baseUrl,
    required this.auth,
    required this.personaId,
    required this.policy,
    required this.fileTransport,
    this.extensions = const RecordApiExtensions(),
    this.clock = DateTime.now,
  }) : _backend = BackendService(auth);

  /// Used to tell whether a signed upload URL has expired.
  final DateTime Function() clock;

  /// A signature this close to expiring is renewed before sending, so it does
  /// not run out between the check and the request.
  static const signatureMargin = Duration(seconds: 30);
  final http.Client client;
  final Uri baseUrl;
  final AuthService auth;

  /// The partner whose records this lists and uploads; null for the account
  /// scope, which only deletes (the account, or records by ID) and reads
  /// deletion jobs.
  final String? personaId;
  final RecordApiExtensions extensions;
  @override
  final RecordPolicy policy;
  final RecordFileTransport fileTransport;
  final BackendService _backend;
  @override
  bool get isPreview => false;
  @override
  bool get canRetryProcessing => extensions.retryProcessing != null;
  @override
  bool get canRetryDeletion => true;
  @override
  bool get canDeleteAccount => true;
  @override
  bool get canPlayOriginal => extensions.originalAudio != null;

  @override
  Future<http.Response> send(
    String method,
    String path, {
    Map<String, String>? query,
    Map<String, Object>? body,
  }) => _request(method, path, query: query, body: body);

  @override
  Future<void> retryProcessing(String id) {
    final hook = extensions.retryProcessing;
    if (hook == null) throw UnsupportedError('Retry API not agreed');
    return hook(this, id);
  }

  @override
  bool get canRequestReflection => personaId != null;

  /// `POST /personas/{id}/style-profile/analysis` with a new `operation_id`:
  /// a manual retry that the server accepts as a new job after a failure,
  /// starting again from the search index (contract, '작업 식별과 재시도
  /// 규칙'). 202 is a new job; 200 returns an existing one.
  @override
  Future<AnalysisStatus> requestReflection({
    required String operationId,
  }) async {
    final response = await _request(
      'POST',
      '/personas/${Uri.encodeComponent(_persona)}/style-profile/analysis',
      body: {'operation_id': operationId},
    );
    final json = jsonDecode(response.body);
    if (json is! Map<String, dynamic>) {
      throw const FormatException('Invalid analysis answer');
    }
    return ProfileAnalysis.fromJson(json).status;
  }

  /// `POST /deletion-jobs/{job_id}/retry`: a `failed` job goes back to
  /// `pending` under the same ID (202). Any other job comes back unchanged
  /// (200), including one taken over by another job, so it is safe to resend.
  @override
  Future<DeletionJob> retryDeletion(DeletionJob job) async =>
      _job(await _request('POST', '/deletion-jobs/${job.id}/retry'));

  /// `DELETE /account`: 202 with the account deletion job. Sent again, it
  /// returns the same job while it is open (also `failed`), unchanged.
  @override
  Future<DeletionJob> deleteAccount() async =>
      _job(await _request('DELETE', '/account'));

  static DeletionJob _job(http.Response response) =>
      DeletionJob.fromJson(jsonDecode(response.body) as Map<String, dynamic>);

  String get _persona =>
      personaId ?? (throw StateError('No partner for this request'));

  @override
  Future<RecordAudioSource> originalAudio(String recordId) {
    final hook = extensions.originalAudio;
    if (hook == null) throw UnsupportedError('Original audio not agreed');
    return hook(this, recordId);
  }

  /// `DELETE /records/{record_id}`: 202 with the deletion job. Sent again
  /// for a record whose deletion is open, it returns that same job.
  @override
  Future<DeletionJob> deleteRecord(String recordId) async =>
      _job(await _request('DELETE', '/records/$recordId'));
  @override
  Future<DeletionJob> deletionJob(String jobId) async =>
      _job(await _request('GET', '/deletion-jobs/$jobId'));
  @override
  Future<List<DeletionJob>> deletionJobs() async {
    final jobs = <String, DeletionJob>{};
    for (var offset = 0; ; offset += 100) {
      final response = await _request(
        'GET',
        '/deletion-jobs',
        query: {'limit': '100', 'offset': '$offset'},
      );
      final items =
          (jsonDecode(response.body) as Map<String, dynamic>)['items'] as List;
      for (final item in items) {
        final job = DeletionJob.fromJson(item as Map<String, dynamic>);
        jobs[job.id] = job;
      }
      if (items.length < 100) return jobs.values.toList();
    }
  }

  bool _fatal(BackendFailure failure) =>
      failure.kind == BackendFailureKind.unauthenticated ||
      failure.kind == BackendFailureKind.staleSession;

  Future<List<TextVersion>> _versions(String recordId) async {
    final response = await _request('GET', '/records/$recordId/text-versions');
    return ((jsonDecode(response.body) as Map<String, dynamic>)['items']
            as List)
        .map((e) => TextVersion.fromJson(e as Map<String, dynamic>))
        .where(
          (e) =>
              e.recordId == recordId &&
              (e.status == 'draft' || e.status == 'confirmed'),
        )
        .toList()
      ..sort((a, b) => b.revision.compareTo(a.revision));
  }

  /// Confirming is not reflecting: the record keeps the reflection the server
  /// reported (`reflection_status`).
  RecordEntry _confirmed(RecordEntry record, DateTime confirmedAt) =>
      record.copyWith(textConfirmed: true, confirmedAt: confirmedAt);

  @override
  Future<RecordReview> review(String recordId) async {
    final record = await _find(recordId);
    if (record == null || record.status == RecordStatus.deleting) {
      throw StateError('Record missing');
    }
    if (record.status != RecordStatus.ready) {
      return RecordReview(record: record);
    }
    final versions = await _versions(recordId);
    final latest = versions.isEmpty ? null : versions.first;
    if (latest == null || latest.status != 'confirmed') {
      return RecordReview(
        record: record.copyWith(
          draftPending:
              record.kind == RecordKind.audio && latest?.status == 'draft',
        ),
        version: latest,
      );
    }
    final at = latest.confirmedAt ?? latest.updatedAt;
    final enriched = _confirmed(record, at);
    return RecordReview(record: enriched, version: latest);
  }

  @override
  Future<TextVersion> saveText(TextVersion version, String content) async {
    if (version.status != 'draft' || content.trim().isEmpty) {
      throw StateError('Invalid draft');
    }
    final response = await _request(
      'PATCH',
      '/text-versions/${version.id}',
      body: {
        'content': content,
        'expected_updated_at': version.updatedAt.toUtc().toIso8601String(),
      },
    );
    final saved = TextVersion.fromJson(
      jsonDecode(response.body) as Map<String, dynamic>,
    );
    if (saved.id != version.id ||
        saved.recordId != version.recordId ||
        saved.status != 'draft') {
      throw StateError('Invalid version');
    }
    return saved;
  }

  @override
  Future<TextVersion> confirmText(TextVersion version) async {
    // Reconcile a previous confirmation whose response was lost.
    final latest = await review(version.recordId);
    if (latest.version?.id != version.id) {
      throw const BackendFailure(BackendFailureKind.generic, code: 'CONFLICT');
    }
    if (latest.version!.status == 'confirmed') {
      if (latest.version!.content == version.content) return latest.version!;
      throw const BackendFailure(BackendFailureKind.generic, code: 'CONFLICT');
    }
    if (latest.version!.updatedAt != version.updatedAt) {
      throw const BackendFailure(BackendFailureKind.generic, code: 'CONFLICT');
    }
    final response = await _request(
      'POST',
      '/text-versions/${version.id}/confirm',
      expectedUpdatedAt: version.updatedAt,
    );
    final confirmed = TextVersion.fromJson(
      jsonDecode(response.body) as Map<String, dynamic>,
    );
    if (confirmed.id != version.id ||
        confirmed.recordId != version.recordId ||
        confirmed.status != 'confirmed' ||
        confirmed.confirmedAt == null) {
      throw StateError('Invalid confirmation');
    }
    return confirmed;
  }

  Future<http.Response> _request(
    String method,
    String path, {
    Map<String, String>? query,
    Map<String, Object?>? body,
    DateTime? expectedUpdatedAt,
    bool allowNotFound = false,
  }) => _backend.run(() async {
    final headers = await auth.authorizationHeaders();
    final uri = baseUrl.replace(
      path: '${baseUrl.path.replaceFirst(RegExp(r'/$'), '')}$path',
      queryParameters: query,
    );
    final request = http.Request(method, uri)..headers.addAll(headers);
    if (expectedUpdatedAt != null) {
      request.headers['X-Expected-Updated-At'] = expectedUpdatedAt
          .toUtc()
          .toIso8601String();
    }
    if (body != null) {
      request.headers['Content-Type'] = 'application/json';
      request.body = jsonEncode(body);
    }
    try {
      final response = await (() async => http.Response.fromStream(
        await client.send(request),
      ))().timeout(const Duration(seconds: 30));
      if (response.statusCode >= 200 && response.statusCode < 300 ||
          allowNotFound && response.statusCode == 404) {
        return response;
      }
      Object? parsed;
      try {
        parsed = jsonDecode(response.body);
      } catch (_) {
        /* No raw body in UI. */
      }
      throw BackendFailure.fromResponse(
        statusCode: response.statusCode,
        body: parsed,
      );
    } on TimeoutException {
      throw const BackendFailure(BackendFailureKind.network, retryable: true);
    } on http.ClientException {
      throw const BackendFailure(BackendFailureKind.network, retryable: true);
    }
  });

  @override
  Future<List<RecordEntry>> list() async =>
      _withConfirmation(await _listRecords());

  /// Stops at the first confirmed record. A record whose `reflection_status`
  /// is past `none` has a confirmed text, reflected or not, so it needs no
  /// lookup; other ready records are looked up only until one is confirmed.
  /// A lookup that failed leaves its record unconfirmed in [list]; here it
  /// means the answer is unknown unless another record is confirmed.
  @override
  Future<bool> hasConfirmedRecord() async {
    final records = await _listRecords();
    if (records.any((record) => record.confirmed)) return true;
    final lookups = records
        .where((r) => r.status == RecordStatus.ready)
        .toList();
    var unchecked = false;
    for (var i = 0; i < lookups.length; i += 4) {
      final results = await Future.wait([
        for (final record in lookups.skip(i).take(4)) _confirmation(record),
      ]);
      if (results.any((r) => r.confirmedAt != null)) return true;
      if (results.any((r) => !r.checked)) unchecked = true;
    }
    if (unchecked) throw const RecordCheckIncomplete();
    return false;
  }

  /// The partner's records as the server lists them, without the
  /// confirmation of their transcripts.
  Future<List<RecordEntry>> _listRecords() async {
    final records = <String, RecordEntry>{};
    for (var offset = 0; ; offset += 100) {
      final response = await _request(
        'GET',
        '/records',
        query: {'persona_id': _persona, 'limit': '100', 'offset': '$offset'},
      );
      final page = jsonDecode(response.body) as Map<String, dynamic>;
      final items = page['items'] as List;
      for (final item in items) {
        final record = RecordEntry.fromJson(item as Map<String, dynamic>);
        if (record.status != RecordStatus.deleting) records[record.id] = record;
      }
      if (items.length < 100) break;
    }
    return records.values.toList();
  }

  /// When [record]'s latest transcript was confirmed (null when it is not);
  /// `draft` is true when the latest one is a draft, and `checked` is false
  /// when the lookup failed.
  Future<({DateTime? confirmedAt, bool draft, bool checked})> _confirmation(
    RecordEntry record,
  ) async {
    try {
      final versions = await _versions(record.id);
      final latest = versions.isEmpty ? null : versions.first;
      return (
        confirmedAt: latest != null && latest.status == 'confirmed'
            ? latest.confirmedAt ?? latest.updatedAt
            : null,
        draft: latest?.status == 'draft',
        checked: true,
      );
    } on BackendFailure catch (failure) {
      if (_fatal(failure)) rethrow;
    } on FormatException {
      // Leave this record unchecked.
    }
    return (confirmedAt: null, draft: false, checked: false);
  }

  /// Rechecks each ready record's latest transcript confirmation.
  /// Confirmation evidence belongs only to this list request, since another
  /// device can create or confirm a new revision between requests.
  /// Looks at most a few records up at once;
  /// a lookup that fails leaves that record as "확인 필요" instead of failing
  /// the whole list.
  Future<List<RecordEntry>> _withConfirmation(List<RecordEntry> records) async {
    final confirmedAt = <String, DateTime>{};
    final drafts = <String>{};
    final lookups = records
        .where((r) => r.status == RecordStatus.ready)
        .toList();
    for (var i = 0; i < lookups.length; i += 4) {
      await Future.wait([
        for (final record in lookups.skip(i).take(4))
          () async {
            final found = await _confirmation(record);
            final at = found.confirmedAt;
            if (at != null) confirmedAt[record.id] = at;
            if (found.draft) drafts.add(record.id);
          }(),
      ]);
    }
    if (confirmedAt.isEmpty && drafts.isEmpty) return records;
    return [
      for (final record in records)
        if (record.status != RecordStatus.ready)
          record
        else if (confirmedAt[record.id] case final at?)
          _confirmed(record, at)
        else if (drafts.contains(record.id) && record.kind == RecordKind.audio)
          record.copyWith(draftPending: true)
        else
          record,
    ];
  }

  Future<RecordEntry?> _find(String id) async {
    final response = await _request('GET', '/records/$id', allowNotFound: true);
    return response.statusCode == 404
        ? null
        : RecordEntry.fromJson(
            jsonDecode(response.body) as Map<String, dynamic>,
          );
  }

  @override
  Future<DeletionJob?> discardUpload(RecordUpload upload) async {
    if (!upload.reservationRequested || upload.stage == UploadStage.done) {
      return null;
    }
    final existing = await _find(upload.id);
    // A record being deleted is hidden from lookups, so a 404 does not show
    // that its original is gone: continue its deletion job if it has one.
    if (existing == null) return _latestDeletionJob(upload.id);
    // An upload that already completed is a finished record: keep it.
    if (existing.status != RecordStatus.uploading &&
        existing.status != RecordStatus.deleting) {
      return null;
    }
    // Deleting the same record again returns the existing job by contract.
    return deleteRecord(upload.id);
  }

  /// The newest deletion job of a record (the list is newest first), or
  /// null when the record never had one.
  Future<DeletionJob?> _latestDeletionJob(String recordId) async {
    for (final job in await deletionJobs()) {
      if (job.targetType == 'record' && job.targetId == recordId) return job;
    }
    return null;
  }

  @override
  Future<void> upload(
    RecordUpload upload,
    void Function() onStageChanged,
  ) async {
    final validation = policy.validate(upload.file);
    if (validation != null) throw StateError(validation);
    if (upload.consentVersion != policy.consentVersion) {
      throw StateError('Consent version changed');
    }
    upload.cancelToken.throwIfCancelled();
    // One automatic renewal per attempt for an expired or refused signature;
    // a second refusal is left to the user's retry.
    var renewed = false;
    // One automatic resend when `/uploaded` finds no original.
    var resent = false;
    while (upload.stage != UploadStage.done) {
      if (upload.stage == UploadStage.complete) {
        resent = await _complete(upload, resend: !resent) || resent;
        onStageChanged();
        continue;
      }
      if (upload.stage == UploadStage.reserve) {
        await _reserve(upload);
        onStageChanged();
        continue;
      }
      upload.cancelToken.throwIfCancelled();
      // An earlier transfer may have stored the file even though its answer
      // was lost: ask the server first (contract: '끊긴 전송·응답 유실').
      if (upload.transferStarted) {
        // The answer may finish the record, so cancelling waits for it.
        upload.confirming = true;
        onStageChanged();
        final bool stored;
        try {
          stored = await _completedAlready(upload);
        } finally {
          upload.confirming = false;
        }
        if (stored) {
          upload.stage = UploadStage.done;
          onStageChanged();
          return;
        }
        onStageChanged();
      }
      upload.cancelToken.throwIfCancelled();
      if (upload.originalStored) {
        upload.stage = UploadStage.complete;
        onStageChanged();
        continue;
      }
      final target = upload.uploadTarget;
      // Renew a signature the device clock sees as expiring, once. A fresh
      // signature that still looks expired means the device clock is off, so
      // it is sent anyway and Storage decides; its refusal is handled below.
      if (!renewed &&
          target != null &&
          target.expiredAt(clock(), margin: signatureMargin)) {
        upload.stage = UploadStage.reserve;
        renewed = true;
        continue;
      }
      upload.reportProgress(0);
      upload.transferStarted = true;
      try {
        await _backend.run(() => fileTransport.ensureUploaded(upload));
      } on RecordStorageRejected catch (rejection) {
        upload.cancelToken.throwIfCancelled();
        // Expired or refused signature: reserve again with the same ID. The
        // next transfer asks `/uploaded` first, in case the file is stored.
        upload.stage = UploadStage.reserve;
        if (renewed) throw _storageFailure(rejection.statusCode);
        renewed = true;
        continue;
      }
      // The file is stored but the user cancelled meanwhile: discard it.
      upload.cancelToken.throwIfCancelled();
      upload.stage = UploadStage.complete;
      onStageChanged();
    }
  }

  /// Tells the server the original is in place. Returns true when the server
  /// had no original (409 `UPLOAD_MISSING`) and [resend] allowed sending it
  /// again; otherwise that failure is rethrown with the upload set to send the
  /// file on the next attempt.
  ///
  /// 409 `UPLOAD_SIZE_MISMATCH` is rethrown as is: a stored original cannot be
  /// replaced, so the caller deletes the record and starts a new one.
  Future<bool> _complete(RecordUpload upload, {required bool resend}) async {
    upload.cancelToken.throwIfCancelled();
    // A previous completion may have succeeded even if its response was lost.
    final existing = await _find(upload.id);
    upload.cancelToken.throwIfCancelled();
    // The record is gone (404): retrying the same record cannot help.
    if (existing == null) throw _recordMissing;
    if (existing.status == RecordStatus.deleting) {
      throw _recordDeleting;
    }
    if (existing.status == RecordStatus.failed) throw _recordFailed;
    if (existing.status != RecordStatus.uploading) {
      // Finished already (an answer was lost, or another request finished
      // it): it must hold this upload's speaker choice to count as such.
      await _checkStoredSpeakers(upload, existing);
    } else {
      try {
        await _uploaded(upload);
      } on BackendFailure catch (failure) {
        if (failure.code == 'CONFLICT') {
          await _settleConflict(upload, failure);
          upload.cancelToken.throwIfCancelled();
          upload.stage = UploadStage.done;
          return false;
        }
        if (failure.code != 'UPLOAD_MISSING') rethrow;
        // Send it again: to the same signature, or to a new one when the
        // reservation gave none (it had said the original was stored).
        upload.stage = upload.uploadTarget == null
            ? UploadStage.reserve
            : UploadStage.transfer;
        upload.originalStored = false;
        upload.transferStarted = false;
        if (!resend) rethrow;
        return true;
      }
    }
    upload.cancelToken.throwIfCancelled();
    upload.stage = UploadStage.done;
    return false;
  }

  /// Reserves the record, or reserves it again with the same ID, which returns
  /// a fresh signed upload (or `upload: null` when the original is already
  /// stored). A record that has moved past `uploading` is finished, and a
  /// finished record is kept even when the user cancelled meanwhile: the
  /// upload ends as done and the caller reports the late cancel.
  Future<void> _reserve(RecordUpload upload) async {
    RecordEntry? existing;
    if (upload.reservationRequested) existing = await _find(upload.id);
    if (existing != null && existing.id != upload.id) {
      throw StateError('Record ID mismatch');
    }
    if (existing?.status == RecordStatus.deleting) {
      throw _recordDeleting;
    }
    if (existing?.status == RecordStatus.failed) throw _recordFailed;
    if (existing != null && existing.status != RecordStatus.uploading) {
      await _checkStoredSpeakers(upload, existing);
      upload.stage = UploadStage.done;
      return;
    }
    upload.cancelToken.throwIfCancelled();
    final firstReservation = !upload.reservationRequested;
    upload.reservationRequested = true;
    final http.Response response;
    try {
      response = await _request(
        'POST',
        '/records',
        body: upload.reservationJson(
          _persona,
          includeSpeakers: policy.sendSpeakerSelection,
        ),
      );
    } on BackendFailure catch (failure) {
      // A first reservation refused this way made no record: there is
      // nothing to look up or delete afterwards.
      if (firstReservation && failure.code == audioRecordUnavailableCode) {
        upload.reservationRequested = false;
      }
      rethrow;
    }
    final json = jsonDecode(response.body) as Map<String, dynamic>;
    final reserved = RecordEntry.fromJson(json);
    if (reserved.id != upload.id) throw StateError('Record ID mismatch');
    if (reserved.status == RecordStatus.deleting) {
      throw _recordDeleting;
    }
    if (reserved.status == RecordStatus.failed) throw _recordFailed;
    if (reserved.status != RecordStatus.uploading) {
      upload.stage = UploadStage.done;
      return;
    }
    upload.cancelToken.throwIfCancelled();
    // Every reservation answer replaces the previous signature.
    final info = json['upload'];
    upload.originalStored = json.containsKey('upload') && info == null;
    upload.uploadTarget = info == null
        ? null
        : RecordUploadTarget.fromJson(info);
    upload.stage = UploadStage.transfer;
  }

  /// Whether this upload states a speaker choice the stored record must hold:
  /// speakers chosen again are always sent, the first choice only when the
  /// policy sends it with the reservation.
  bool _choseSpeakers(RecordUpload upload) =>
      upload.speakersChanged ||
      (policy.sendSpeakerSelection && upload.targetSpeaker != null);

  /// A record already past `uploading` keeps the speakers it was confirmed
  /// with; `/uploaded` never changes them. When they are not this upload's
  /// choice, the upload is marked as a conflict instead of a plain success.
  Future<void> _checkStoredSpeakers(
    RecordUpload upload,
    RecordEntry record,
  ) async {
    if (!_choseSpeakers(upload)) return;
    final stored = record.speakers;
    if (stored != null) {
      if (!stored.matches(upload.targetSpeaker, upload.providerSpeaker)) {
        _markConflict(upload, stored);
      }
      return;
    }
    // The record does not show its speakers: the server compares them.
    if (!upload.speakersChanged) return;
    try {
      await _uploaded(upload);
    } on BackendFailure catch (failure) {
      if (failure.code != 'CONFLICT') rethrow;
      await _settleConflict(upload, failure);
    }
  }

  /// 409 `CONFLICT` from `/uploaded`: the record failed, is being deleted, or
  /// was already confirmed with other speakers. Looks it up again to tell
  /// which (contract: '기록을 다시 조회해 저장된 화자를 확인하고 알림').
  Future<void> _settleConflict(
    RecordUpload upload,
    BackendFailure conflict,
  ) async {
    final record = await _find(upload.id);
    if (record == null) throw _recordMissing;
    switch (record.status) {
      case RecordStatus.deleting:
        throw _recordDeleting;
      case RecordStatus.failed:
        throw _recordFailed;
      case RecordStatus.uploading:
        throw conflict;
      case RecordStatus.uploaded ||
          RecordStatus.processing ||
          RecordStatus.ready:
        final stored = record.speakers;
        if (stored == null ||
            !stored.matches(upload.targetSpeaker, upload.providerSpeaker)) {
          _markConflict(upload, stored);
        }
    }
  }

  void _markConflict(RecordUpload upload, StoredSpeakers? stored) {
    upload.speakerConflict = true;
    upload.storedSpeakers = stored;
  }

  /// Asks `/uploaded` whether an earlier transfer already stored the file.
  /// `UPLOAD_MISSING` means it did not, and the file is sent.
  Future<bool> _completedAlready(RecordUpload upload) async {
    try {
      await _uploaded(upload);
      return true;
    } on BackendFailure catch (failure) {
      if (failure.code == 'CONFLICT') {
        await _settleConflict(upload, failure);
        return true;
      }
      if (failure.code != 'UPLOAD_MISSING') rethrow;
      upload.transferStarted = false;
      return false;
    }
  }

  @override
  Future<RecordEntry?> fetchRecord(String recordId) => _find(recordId);

  @override
  Future<void> completeUpload(
    String recordId, {
    Map<String, String?>? speakers,
  }) async {
    _checkProcessed(
      await _request(
        'POST',
        '/records/$recordId/uploaded',
        body: speakers == null || speakers.isEmpty ? null : speakers,
      ),
    );
  }

  /// `/uploaded` processes the original within the request, so its `200`
  /// can carry a record that failed (`status: failed`, for example
  /// `record_stt_failed`): that is not a finished upload. A body without a
  /// readable status is left to the record lookups that follow.
  void _checkProcessed(http.Response response) {
    Object? json;
    try {
      json = jsonDecode(response.body);
    } on FormatException {
      return;
    }
    final status = json is Map ? json['status'] : null;
    if (status == RecordStatus.failed.name) throw _recordFailed;
    if (status == RecordStatus.deleting.name) throw _recordDeleting;
  }

  /// `POST /records/{id}/uploaded`, with speakers chosen again if any.
  ///
  /// A speaker error (422 `SPEAKER_*`) means the server has the original and
  /// read its speakers, so the record waits at the completion step: choosing
  /// again calls `/uploaded` only, without sending the file again.
  Future<void> _uploaded(RecordUpload upload) async {
    final body = upload.uploadedJson();
    try {
      _checkProcessed(
        await _request(
          'POST',
          '/records/${upload.id}/uploaded',
          body: body.isEmpty ? null : body,
        ),
      );
    } on BackendFailure catch (failure) {
      if (isSpeakerFailure(failure)) {
        upload.stage = UploadStage.complete;
        upload.transferStarted = false;
      }
      rethrow;
    }
  }

  static const _recordMissing = BackendFailure(
    BackendFailureKind.generic,
    code: 'NOT_FOUND',
    statusCode: 404,
  );
  static const _recordDeleting = BackendFailure(
    BackendFailureKind.generic,
    code: 'RECORD_DELETING',
  );

  /// The server could not process the record (`status: failed`). It is not a
  /// finished upload, and the same record cannot be sent again.
  static const _recordFailed = BackendFailure(
    BackendFailureKind.generic,
    code: 'RECORD_FAILED',
  );

  /// Storage still refuses after a renewed signature. Retrying the same
  /// record reserves it again, and the session stays signed in.
  BackendFailure _storageFailure(int? statusCode) => BackendFailure(
    BackendFailureKind.generic,
    code: 'STORAGE_REJECTED',
    retryable: true,
    statusCode: statusCode,
  );
}
