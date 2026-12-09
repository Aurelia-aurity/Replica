import 'dart:async';
import 'dart:math';

enum RecordKind { text, audio }

enum RecordStatus { uploading, uploaded, processing, ready, failed, deleting }

/// `reflection_status` of a record (#137): whether its confirmed text has
/// reached both the search index and the speech profile. Confirming is not
/// reflecting: a confirmed record stays `pending` until an analysis publishes
/// it, and is `failed` when that analysis failed or left all its lines out.
/// `none` means nothing is confirmed (or the record is not ready).
enum ReflectionStatus { none, pending, reflected, failed }

/// How far a confirmed transcript has reached the personalization pipeline,
/// as the record screens show it.
///
/// Server records take it from [ReflectionStatus]: `pending` is [processing],
/// `reflected` is [reflected], `failed` is [failed] and `none` is [unknown].
/// The preview has no server and shows its saved records as [reflected].
enum ReviewProfileState {
  unknown,
  available,
  processing,
  reflected,
  delayed,
  failed,
}

/// Whitespace as the server's Python `str.strip()` sees it. Dart's `trim()`
/// differs slightly (it also removes U+FEFF and keeps U+001C–U+001F).
const _serverWhitespace = {
  0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x1c, 0x1d, 0x1e, 0x1f, 0x20, 0x85, 0xa0, //
  0x1680, 0x2000, 0x2001, 0x2002, 0x2003, 0x2004, 0x2005, 0x2006, 0x2007,
  0x2008, 0x2009, 0x200a, 0x2028, 0x2029, 0x202f, 0x205f, 0x3000,
};

/// Removes leading and trailing whitespace as the server does, for speaker
/// names read from a file and compared with the stored ones.
String stripLikeServer(String text) {
  final runes = text.runes.toList();
  var start = 0, end = runes.length;
  while (start < end && _serverWhitespace.contains(runes[start])) {
    start++;
  }
  while (end > start && _serverWhitespace.contains(runes[end - 1])) {
    end--;
  }
  return String.fromCharCodes(runes.sublist(start, end));
}

/// Whether [text] has nothing but whitespace, as the server sees it.
bool isBlankLikeServer(String text) =>
    text.runes.every(_serverWhitespace.contains);

/// Whether two speaker names (or two missing ones) are the same for the
/// server.
bool sameSpeakerName(String? a, String? b) =>
    a == null || b == null ? a == b : stripLikeServer(a) == stripLikeServer(b);

/// The speaker pair stored on a record (`target_speaker`, `provider_speaker`).
class StoredSpeakers {
  const StoredSpeakers({this.target, this.provider});
  final String? target;
  final String? provider;

  /// Whether [target] and [provider] are the stored pair, comparing names
  /// after removing surrounding whitespace as the server does.
  bool matches(String? target, String? provider) =>
      sameSpeakerName(this.target, target) &&
      sameSpeakerName(this.provider, provider);
}

class RecordEntry {
  const RecordEntry({
    required this.id,
    required this.name,
    required this.kind,
    required this.status,
    required this.createdAt,
    this.sizeBytes,
    this.durationSeconds,
    bool confirmed = false,
    this.textConfirmed = false,
    this.draftPending = false,
    this.reflection,
    ReviewProfileState? personalization,
    this.confirmedAt,
    this.errorCode,
    this.speakers,
  }) : personalization =
           personalization ??
           (reflection == ReflectionStatus.pending
               ? ReviewProfileState.processing
               : reflection == ReflectionStatus.reflected
               ? ReviewProfileState.reflected
               : reflection == ReflectionStatus.failed
               ? ReviewProfileState.failed
               // The preview has no server: a saved record is reflected.
               : reflection == null && confirmed
               ? ReviewProfileState.reflected
               : ReviewProfileState.unknown);
  final String id;
  final String name;
  final RecordKind kind;
  final RecordStatus status;
  final DateTime createdAt;
  final int? sizeBytes;
  final int? durationSeconds;

  /// The latest transcript was found confirmed on the server.
  final bool textConfirmed;

  /// The latest audio transcript was found to be a draft waiting for the
  /// user's confirmation, even if an earlier revision is confirmed. Text
  /// records have no confirm step in the app, so they never set it.
  final bool draftPending;

  /// What the server reported as `reflection_status`; null for records that
  /// did not come from the server (the preview).
  final ReflectionStatus? reflection;
  final DateTime? confirmedAt;
  final ReviewProfileState personalization;

  /// Safe failure code from the server record (never a raw message).
  final String? errorCode;

  /// The speakers the server stored for a KakaoTalk record; null when the
  /// record object did not carry the fields.
  final StoredSpeakers? speakers;

  /// The record has a confirmed text (확정): its latest transcript was found
  /// confirmed, or the server reports how far a confirmed text of it has been
  /// reflected. Confirmed is not reflected: a new conversation needs only a
  /// confirmed record (#137).
  bool get confirmed =>
      textConfirmed ||
      (reflection != null && reflection != ReflectionStatus.none) ||
      (reflection == null && personalization == ReviewProfileState.reflected);

  /// `/uploaded` refused the speakers (`error_code: speaker_*`) and the record
  /// waits in `uploading` for the user to choose them. Not in progress: it
  /// does not move until the user opens it.
  bool get needsSpeakerCheck =>
      status == RecordStatus.uploading &&
      (errorCode?.startsWith('speaker_') ?? false);

  /// The file is still being uploaded or processed, so the record cannot be
  /// opened yet.
  bool get locked =>
      !needsSpeakerCheck &&
      (status == RecordStatus.uploading ||
          status == RecordStatus.uploaded ||
          status == RecordStatus.processing);

  /// Something is still under way for this record: the upload and processing
  /// ([locked]), or the reflection of its confirmed text (`pending`). The
  /// records screens keep checking its state meanwhile.
  bool get inProgress =>
      locked ||
      (status == RecordStatus.ready &&
          personalization == ReviewProfileState.processing);

  RecordEntry copyWith({
    RecordStatus? status,
    bool? textConfirmed,
    bool? draftPending,
    ReviewProfileState? personalization,
    DateTime? confirmedAt,
    String? errorCode,
  }) => RecordEntry(
    id: id,
    name: name,
    kind: kind,
    status: status ?? this.status,
    createdAt: createdAt,
    sizeBytes: sizeBytes,
    durationSeconds: durationSeconds,
    textConfirmed: textConfirmed ?? this.textConfirmed,
    draftPending: draftPending ?? this.draftPending,
    reflection: reflection,
    personalization: personalization ?? this.personalization,
    confirmedAt: confirmedAt ?? this.confirmedAt,
    errorCode: errorCode ?? this.errorCode,
    speakers: speakers,
  );

  RecordEntry withTextConfirmed() => copyWith(textConfirmed: true);

  factory RecordEntry.fromJson(Map<String, dynamic> json) => RecordEntry(
    id: json['id'] as String,
    name: json['original_name'] as String,
    kind: RecordKind.values.byName(json['kind'] as String),
    status: RecordStatus.values.byName(json['status'] as String),
    createdAt: DateTime.parse(json['created_at'] as String),
    sizeBytes: json['size_bytes'] as int?,
    errorCode: json['error_code'] as String?,
    // Left out or unknown is read as the contract's default, `none`.
    reflection: switch (json['reflection_status']) {
      'pending' => ReflectionStatus.pending,
      'reflected' => ReflectionStatus.reflected,
      'failed' => ReflectionStatus.failed,
      _ => ReflectionStatus.none,
    },
    speakers:
        json.containsKey('target_speaker') ||
            json.containsKey('provider_speaker')
        ? StoredSpeakers(
            target: json['target_speaker'] as String?,
            provider: json['provider_speaker'] as String?,
          )
        : null,
  );

  String get statusLabel => switch (status) {
    RecordStatus.uploading =>
      needsSpeakerCheck
          ? '확인 필요'
          : kind == RecordKind.audio
          ? '전사 중'
          : '반영 중',
    RecordStatus.uploaded ||
    RecordStatus.processing => kind == RecordKind.audio ? '전사 중' : '반영 중',
    // A newer draft asks for the user first, whatever an earlier confirmed
    // revision has reached.
    RecordStatus.ready when draftPending => '확인 필요',
    RecordStatus.ready => switch (personalization) {
      ReviewProfileState.reflected => '반영됨',
      ReviewProfileState.processing => '반영 중',
      ReviewProfileState.delayed => '반영 지연',
      ReviewProfileState.failed => '반영 실패',
      // Confirmed, but the server reports no reflection under way.
      _ => confirmed ? '확정됨' : '확인 필요',
    },
    RecordStatus.failed => '실패',
    RecordStatus.deleting => '삭제 중',
  };

  String get failureLabel =>
      kind == RecordKind.audio ? '전사에 실패했어요' : '기록 처리에 실패했어요';
}

class RecordFile {
  const RecordFile({
    required this.name,
    required this.sizeBytes,
    required this.openRead,
  });
  final String name;
  final int sizeBytes;
  final Stream<List<int>> Function() openRead;
  String get extension =>
      name.contains('.') ? name.split('.').last.toLowerCase() : '';
  RecordKind get kind =>
      extension == 'txt' ? RecordKind.text : RecordKind.audio;
  String get mimeType => switch (extension) {
    'txt' => 'text/plain',
    'wav' => 'audio/wav',
    'mp3' => 'audio/mpeg',
    'm4a' => 'audio/mp4',
    _ => 'application/octet-stream',
  };
}

/// 422 `AUDIO_RECORD_UNAVAILABLE` (`field: kind`, `retryable: false`) on
/// `POST /records`: the server takes no audio records in this environment
/// (production, PR #181 / #174). It makes no record and no signed upload, so
/// the original never leaves the device.
const audioRecordUnavailableCode = 'AUDIO_RECORD_UNAVAILABLE';

class RecordPolicy {
  const RecordPolicy({
    required this.maxBytes,
    required this.consentVersion,
    this.sendSpeakerSelection = true,
  });

  /// The real record service's policy. The size is the app-backend contract's
  /// limit (25 MiB; larger files get 413 `FILE_TOO_LARGE`). The consent version
  /// is the app's label for its current consent text, kept until the wording
  /// and its version are agreed (#103).
  static const contract = RecordPolicy(
    maxBytes: 26214400,
    consentVersion: 'records-personalization-v1',
  );
  final int maxBytes;
  final String consentVersion;

  /// Sends `target_speaker` (and `provider_speaker` when the chat has two or
  /// more speakers) with the reservation, as the app-backend contract
  /// specifies. Turn it off to keep the first selection on the device only;
  /// speakers chosen again because the server asked for them (422
  /// `SPEAKER_*`) are sent with `/uploaded` either way.
  final bool sendSpeakerSelection;
  String? validate(RecordFile file) {
    if (!const ['txt', 'wav', 'mp3', 'm4a'].contains(file.extension)) {
      return '지원하지 않는 형식이에요. .txt, .wav, .mp3, .m4a 파일을 선택해 주세요.';
    }
    if (file.name.trim().isEmpty || file.name.runes.length > 255) {
      return '파일 이름은 1~255자로 지정해 주세요.';
    }
    if (file.sizeBytes <= 0) return '빈 파일은 올릴 수 없어요.';
    if (file.sizeBytes > maxBytes) {
      return '파일은 ${formatBytes(maxBytes)} 이하로 선택해 주세요.';
    }
    return null;
  }
}

enum UploadStage { reserve, transfer, complete, done }

/// Where and how one original file is sent: the signed upload information
/// `POST /records` returns as `upload`. The app adds no URL, bucket path or
/// authorization header of its own.
class RecordUploadTarget {
  const RecordUploadTarget({
    required this.url,
    this.method = 'PUT',
    this.headers = const {},
    this.expiresAt,
  });

  /// Reads the reservation's `upload` object; throws [FormatException] when a
  /// field is missing or has the wrong type.
  factory RecordUploadTarget.fromJson(Object? json) {
    if (json is! Map) throw const FormatException('upload is not an object');
    final url = json['url'];
    final method = json['method'];
    final headers = json['headers'] ?? const <String, Object?>{};
    final expiresAt = json['expires_at'];
    final parsed = url is String ? Uri.tryParse(url) : null;
    if (parsed == null || !parsed.hasScheme || parsed.host.isEmpty) {
      throw const FormatException('upload.url is not an absolute URL');
    }
    if (method is! String || method.isEmpty) {
      throw const FormatException('upload.method is missing');
    }
    if (headers is! Map ||
        headers.entries.any((e) => e.key is! String || e.value is! String)) {
      throw const FormatException('upload.headers is not a string map');
    }
    if (expiresAt is! String) {
      throw const FormatException('upload.expires_at is missing');
    }
    return RecordUploadTarget(
      url: parsed,
      method: method.toUpperCase(),
      headers: Map.unmodifiable(headers.cast<String, String>()),
      expiresAt: DateTime.parse(expiresAt),
    );
  }

  final Uri url;
  final String method;
  final Map<String, String> headers;

  /// After this the signature no longer works and the record is reserved
  /// again with the same ID for a new one.
  final DateTime? expiresAt;

  bool expiredAt(DateTime now, {Duration margin = Duration.zero}) {
    final end = expiresAt;
    return end != null && !now.add(margin).isBefore(end);
  }
}

/// Raised inside an upload when the user cancelled it.
class UploadCancelled implements Exception {
  const UploadCancelled();
}

class UploadCancelToken {
  final _completer = Completer<void>();
  bool get isCancelled => _completer.isCompleted;
  Future<void> get whenCancelled => _completer.future;
  void cancel() {
    if (!_completer.isCompleted) _completer.complete();
  }

  void throwIfCancelled() {
    if (isCancelled) throw const UploadCancelled();
  }
}

class RecordUpload {
  RecordUpload({
    required this.file,
    required this.consentAt,
    required this.consentVersion,
    this.targetSpeaker,
    this.providerSpeaker,
  }) : id = _uuid();
  final String id;
  final RecordFile file;
  final DateTime consentAt;
  final String consentVersion;

  /// A new record (new ID) for the same file, consent and speaker choice,
  /// for when the stored original cannot be fixed under this record.
  RecordUpload restart() => RecordUpload(
    file: file,
    consentAt: consentAt,
    consentVersion: consentVersion,
    targetSpeaker: targetSpeaker,
    providerSpeaker: providerSpeaker,
  );

  /// Chosen on SC-04 for KakaoTalk exports. Names stay in memory only. They
  /// change when the server asks to choose again after the upload.
  String? targetSpeaker;
  String? providerSpeaker;

  /// The speakers were chosen again after the server refused them, so the
  /// next `/uploaded` carries them (an explicit null clears a value).
  bool speakersChanged = false;

  /// The record was already confirmed with other speakers than this upload's
  /// choice (for example by another device). It is stored, but not with the
  /// chosen speakers, which this upload cannot change. [storedSpeakers] holds
  /// what the server keeps when it said so.
  bool speakerConflict = false;
  StoredSpeakers? storedSpeakers;

  /// `/uploaded` is being asked whether an earlier transfer already stored
  /// the file. Cancelling is locked meanwhile: the answer may finish the
  /// record, and a finished record is never deleted.
  bool confirming = false;

  /// Body of `POST /records/{id}/uploaded`. Leaving the keys out keeps the
  /// reserved values. Speakers chosen again are always sent: the server asked
  /// for them, even when [RecordPolicy.sendSpeakerSelection] kept the first
  /// choice off the reservation.
  Map<String, Object?> uploadedJson() => speakersChanged
      ? {'target_speaker': targetSpeaker, 'provider_speaker': providerSpeaker}
      : const {};
  UploadStage stage = UploadStage.reserve;
  bool reservationRequested = false;

  /// Signed upload information from the latest reservation, if it gave one.
  RecordUploadTarget? uploadTarget;

  /// The latest reservation answered `upload: null`: the original is already
  /// in Storage, so it is not sent again.
  bool originalStored = false;

  /// A transfer was started, so the original may already be stored. The next
  /// attempt asks `/uploaded` first instead of sending the file again.
  bool transferStarted = false;
  final cancelToken = UploadCancelToken();

  /// Bytes handed to the transport for the current transfer attempt.
  int bytesSent = 0;
  void Function()? onProgress;
  double? get progress => file.sizeBytes <= 0
      ? null
      : (bytesSent / file.sizeBytes).clamp(0.0, 1.0).toDouble();
  void reportProgress(int sent) {
    bytesSent = sent.clamp(0, file.sizeBytes);
    onProgress?.call();
  }

  Map<String, Object> reservationJson(
    String personaId, {
    bool includeSpeakers = false,
  }) => {
    'record_id': id,
    'persona_id': personaId,
    'kind': file.kind.name,
    'original_name': file.name,
    'mime_type': file.mimeType,
    'size_bytes': file.sizeBytes,
    'consent_at': consentAt.toUtc().toIso8601String(),
    'consent_version': consentVersion,
    if (includeSpeakers && targetSpeaker != null)
      'target_speaker': targetSpeaker!,
    if (includeSpeakers && providerSpeaker != null)
      'provider_speaker': providerSpeaker!,
  };
}

/// A new id for one request the server deduplicates by id (a reflection
/// request's `operation_id`); retries of the same request reuse it.
String newOperationId() => _uuid();

String _uuid() {
  final random = Random.secure();
  final bytes = List.generate(16, (_) => random.nextInt(256));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  final hex = bytes.map((b) => b.toRadixString(16).padLeft(2, '0')).join();
  return '${hex.substring(0, 8)}-${hex.substring(8, 12)}-${hex.substring(12, 16)}-${hex.substring(16, 20)}-${hex.substring(20)}';
}

String formatBytes(int bytes) => bytes < 1024
    ? '$bytes B'
    : bytes < 1024 * 1024
    ? '${(bytes / 1024).toStringAsFixed(1)} KB'
    : '${(bytes / (1024 * 1024)).toStringAsFixed(1)} MB';
