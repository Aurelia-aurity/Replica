import 'dart:async';

import 'package:flutter/foundation.dart';

import '../services/backend_service.dart';

class DeletionJob {
  const DeletionJob({
    required this.id,
    required this.targetId,
    required this.targetType,
    required this.status,
    required this.remaining,
    this.attemptCount,
    this.lastErrorCode,
    this.nextAttemptAt,
    this.parentJobId,
  });
  final String id, targetId, targetType, status;
  final List<String> remaining;
  final int? attemptCount;

  /// Safe failure code of the last attempt (never a raw server message).
  final String? lastErrorCode;

  /// When the server tries again; only set while a `pending` job waits.
  final DateTime? nextAttemptAt;

  /// The `persona` or `account` job that took this job over. That job does
  /// the work, so this one never shows a failure or a retry of its own.
  final String? parentJobId;

  bool get complete => status == 'completed' && remaining.isEmpty;

  /// Taken over by another job and not finished yet (contract:
  /// `parent_job_id`). Its own status and error are not the user's to act on.
  bool get absorbed => parentJobId != null && !complete;

  bool get failed =>
      !absorbed && (status == 'failed' || (status == 'completed' && !complete));

  /// Still being worked on by the server; checking again may change the state.
  bool get running => !complete && !failed;

  /// Waiting with no failure for the upload signatures already handed out to
  /// expire, after which the server checks once more that no file is left
  /// (contract: 'Storage 완료 확정'). Not a failure: '삭제를 마무리하는 중'.
  bool get finishing =>
      !absorbed &&
      status == 'pending' &&
      nextAttemptAt != null &&
      lastErrorCode == null;

  /// A step failed and the server tries again on its own at [nextAttemptAt].
  bool get retryingAutomatically =>
      !absorbed &&
      status == 'pending' &&
      nextAttemptAt != null &&
      lastErrorCode != null;

  factory DeletionJob.fromJson(Map<String, dynamic> json) => DeletionJob(
    id: json['id'] as String,
    targetId: json['target_id'] as String,
    targetType: json['target_type'] as String,
    status: json['status'] as String,
    remaining: (json['remaining_steps'] as List).cast<String>(),
    attemptCount: json['attempt_count'] as int?,
    lastErrorCode: json['last_error_code'] as String?,
    nextAttemptAt: json['next_attempt_at'] is String
        ? DateTime.tryParse(json['next_attempt_at'] as String)
        : null,
    parentJobId: json['parent_job_id'] as String?,
  );

  /// The deletion request a job of [parentType] is, as the user knows it.
  static String requestLabel(String? parentType) => switch (parentType) {
    'account' => '계정 삭제',
    'persona' => '대화 상대 삭제',
    _ => '다른 삭제 요청',
  };

  /// What a job taken over by a job of [parentType] is part of.
  static String absorbedLabel(String? parentType) =>
      '${requestLabel(parentType)}에 포함됨';

  /// One line on where the job stands, for cards and notices. A job taken
  /// over also says when its [parent], once checked, partly failed.
  String statusLabel({String? parentType, DeletionJob? parent}) => complete
      ? '삭제 완료'
      : absorbed
      ? '${absorbedLabel(parentType)}${parent?.failed ?? false ? ' · 일부 삭제 실패' : ''}'
      : failed
      ? '일부 삭제 실패${remaining.isEmpty ? '' : ' · 남은 항목: $remainingLabel'}'
      : finishing
      ? '삭제를 마무리하는 중'
      : retryingAutomatically
      ? '자동으로 다시 시도하는 중${remaining.isEmpty ? '' : ' · 남은 항목: $remainingLabel'}'
      : remaining.isNotEmpty
      ? '삭제 진행 중 · 남은 항목: $remainingLabel'
      : '삭제 상태 확인 필요';

  /// Steps this kind of deletion goes through, in order.
  List<String> get steps => [
    'storage',
    'database',
    'external_index',
    'adapter',
    if (targetType == 'account') 'auth',
  ];

  /// Steps that are finished (everything in scope that is no longer pending).
  List<String> get doneSteps =>
      steps.where((step) => !remaining.contains(step)).toList();

  static String stepLabel(String step) => switch (step) {
    'storage' => '원본 파일',
    'database' => '기록·전사문',
    'external_index' => '검색 색인',
    'adapter' => '개인화 산출물',
    'auth' => '계정 정보',
    _ => '기타 자료',
  };

  String get remainingLabel => remaining.map(stepLabel).join(' · ');
}

abstract class RecordDeletionService {
  bool get canDeleteAccount;
  bool get canRetryDeletion;
  Future<DeletionJob> deleteRecord(String recordId);
  Future<DeletionJob> deleteAccount();
  Future<DeletionJob> deletionJob(String jobId);
  Future<List<DeletionJob>> deletionJobs();
  Future<DeletionJob> retryDeletion(DeletionJob job);
}

class RecordDeletionController extends ChangeNotifier {
  RecordDeletionController({
    required this.service,
    required this.targetId,
    this.account = false,
    this.job,
  });
  final RecordDeletionService service;
  final String targetId;
  final bool account;
  DeletionJob? job;
  bool busy = false, disposed = false;

  /// True while a deletion sheet shows this job and has not closed yet. The
  /// sheet then reports the outcome itself when the user closes it.
  bool presented = false;

  /// Set once a sheet closed reporting the deletion as complete; the screen
  /// that opened it handles the outcome, so it is never reported again.
  bool reported = false;

  /// Called by a sheet as it starts closing with [complete]. From then on a
  /// completion that arrives (even during the closing animation) is reported
  /// by whoever listens to this controller, not by the closed sheet.
  void release({required bool complete}) {
    presented = false;
    if (complete) reported = true;
  }

  String? error;
  String? label;

  /// Type (`persona` · `account`) of the job that took [job] over, when the
  /// app knows that job; see [DeletionJob.absorbedLabel].
  String? parentType;

  /// The job that took [job] over, as last listed or checked. The app follows
  /// that job (contract: `parent_job_id`), so checking [job] asks for it.
  DeletionJob? parentJob;

  /// [parentJob] while [job] is taken over and not finished.
  DeletionJob? get followed => (job?.absorbed ?? false) ? parentJob : null;

  /// A new request returned a job that was already under way: the same
  /// deletion had been requested before (contract: the same `DELETE` answers
  /// 202 with the open job, unchanged). Its progress is shown as is.
  bool resumed = false;

  /// The login is gone but the account deletion has not completed (401
  /// `ACCOUNT_DELETION_INCOMPLETE`). Not complete: checked again with the
  /// same token.
  bool accountFinishing = false;

  /// The server reported the account deletion as completed (401
  /// `ACCOUNT_DELETED`), which is how a deleted login learns it.
  bool accountDeleted = false;

  Timer? _watch;
  int _watchChecks = 0;
  bool get complete => accountDeleted || (job?.complete ?? false);

  /// Whether checking again may change what the user sees. A job taken over
  /// is checked while the job that took it over is still being worked on.
  bool get inProgress =>
      !complete &&
      (accountFinishing || (followed?.running ?? job?.running ?? false));

  /// Where the job stands, in one line (see [DeletionJob.statusLabel]).
  String get statusLabel => complete
      ? '삭제 완료'
      : accountFinishing
      ? '계정 삭제를 마무리하는 중'
      : job?.statusLabel(parentType: parentType, parent: followed) ??
            '삭제 상태 확인 필요';
  void changed() {
    if (!disposed) notifyListeners();
  }

  /// Checks a running job again every [interval], at most [maxChecks] times.
  /// A failed job is never re-checked on its own; the user decides to retry.
  void watch({
    Duration interval = const Duration(seconds: 3),
    int maxChecks = 20,
  }) {
    _watch?.cancel();
    _watchChecks = 0;
    void schedule() {
      if (disposed || _watchChecks >= maxChecks || !inProgress) return;
      _watch = Timer(interval, () async {
        _watchChecks++;
        if (!busy && !disposed) await execute();
        schedule();
      });
    }

    schedule();
  }

  void stopWatching() {
    _watch?.cancel();
    _watch = null;
  }

  @override
  void dispose() {
    disposed = true;
    stopWatching();
    super.dispose();
  }

  Future<bool> execute({bool retry = false}) async {
    if (job == null && account && !service.canDeleteAccount) {
      error = '계정 전체 삭제는 아직 연결되지 않았어요.';
      changed();
      return false;
    }
    if (busy || complete) return complete;
    busy = true;
    error = null;
    changed();
    try {
      final previous = job;
      // A job taken over by another one is followed through that job and
      // never retried on its own.
      if (previous != null && previous.absorbed) {
        await _checkParent(previous);
        return !disposed && complete;
      }
      final retrying = retry && previous != null && service.canRetryDeletion;
      final result = previous == null
          ? await (account
                ? service.deleteAccount()
                : service.deleteRecord(targetId))
          : retrying
          ? await service.retryDeletion(previous)
          : await service.deletionJob(previous.id);
      if (disposed) return false;
      if (result.targetType != (account ? 'account' : 'record') ||
          (!account && result.targetId != targetId) ||
          (previous != null &&
              (result.id != previous.id ||
                  result.targetId != previous.targetId))) {
        throw StateError('Deletion target mismatch');
      }
      if (previous == null) resumed = _underWay(result);
      job = result;
      accountFinishing = false;
      return complete;
    } on BackendFailure catch (failure) {
      if (disposed) return false;
      if (account && failure.code == accountDeletedCode) {
        accountDeleted = true;
        accountFinishing = false;
        return true;
      }
      if (account && failure.code == accountDeletionIncompleteCode) {
        accountFinishing = true;
        return false;
      }
      error = failure.code == accountDeletingCode
          ? '계정 삭제가 진행 중이라 이 기록만 따로 지울 수 없어요. 계정 삭제에서 함께 지워져요.'
          : _unchecked;
      return false;
    } catch (_) {
      error = _unchecked;
      return false;
    } finally {
      busy = false;
      changed();
    }
  }

  static const _unchecked = '삭제 상태를 확인하지 못했어요. 완료로 처리하지 않았으니 다시 확인해 주세요.';

  /// Checks the job that took [child] over (contract: the app follows the
  /// parent). [child] itself changes only when the parent's `database` step
  /// closes it, or when an account deletion takes the parent over and moves
  /// [child] to itself, so [child] is asked for again only then.
  Future<void> _checkParent(DeletionJob child, {bool moved = false}) async {
    final parentId = child.parentJobId!;
    final parent = await service.deletionJob(parentId);
    if (disposed) return;
    if (parent.id != parentId ||
        (parent.targetType != 'persona' && parent.targetType != 'account')) {
      throw StateError('Deletion parent mismatch');
    }
    parentJob = parent;
    parentType = parent.targetType;
    if (!parent.complete &&
        parent.parentJobId == null &&
        parent.remaining.contains('database')) {
      return;
    }
    final current = await service.deletionJob(child.id);
    if (disposed) return;
    if (current.id != child.id ||
        current.targetType != child.targetType ||
        current.targetId != child.targetId) {
      throw StateError('Deletion target mismatch');
    }
    job = current;
    if (current.absorbed && current.parentJobId != parentId) {
      parentJob = null;
      parentType = null;
      // Moved to the account deletion: follow that one instead, once.
      if (!moved) await _checkParent(current, moved: true);
    }
  }

  /// Whether a job a new request returned had been under way before: a new
  /// job is `pending` with no attempt yet, no wait and no parent.
  static bool _underWay(DeletionJob job) =>
      job.status != 'pending' ||
      (job.attemptCount ?? 0) > 0 ||
      job.nextAttemptAt != null ||
      job.parentJobId != null;
}
