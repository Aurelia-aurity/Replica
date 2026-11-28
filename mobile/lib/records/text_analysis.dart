import 'dart:async';
import 'dart:convert';

import 'record_models.dart';

class ChatSpeaker {
  const ChatSpeaker(this.name, [this.messages]);
  final String name;

  /// Messages counted on the device; null for names the server listed.
  final int? messages;
}

/// Result of inspecting a `.txt` file on the device (SC-04 items 2–4).
///
/// Only speaker names and message counts are kept, in memory, and nothing is
/// sent anywhere. Message bodies are never stored.
class TextAnalysis {
  const TextAnalysis({
    required this.kakao,
    this.speakers = const [],
    this.messages = 0,
  });
  static const plain = TextAnalysis(kakao: false);

  /// The speakers the server found in the uploaded file (`error.speakers`),
  /// most messages first. The server's judgment is final, so it replaces what
  /// the device found. An empty list means the server did not see a chat.
  factory TextAnalysis.fromServer(List<String> names) => names.isEmpty
      ? plain
      : TextAnalysis(
          kakao: true,
          speakers: [for (final name in names) ChatSpeaker(name)],
        );
  final bool kakao;
  final List<ChatSpeaker> speakers;
  final int messages;

  /// Every chat export asks whose speech to learn, even with one speaker:
  /// the file alone cannot tell whether that person is the provider or the
  /// conversation partner, so the user confirms it by picking them.
  bool get needsSpeakerSelection => kakao && speakers.isNotEmpty;

  /// Naming who provided the file needs a second person in it. A file with
  /// one speaker leaves the provider out rather than guessing one.
  bool get needsProviderSelection => kakao && speakers.length >= 2;

  bool get singleSpeaker => kakao && speakers.length == 1;
  String get label => kakao ? '카카오톡 대화로 인식됨' : '일반 텍스트';
}

/// The text is not valid UTF-8. The server reads text as UTF-8 (a BOM is
/// allowed) and refuses a file with even one broken byte, so the app does not
/// upload it.
class TextNotUtf8 implements Exception {
  const TextNotUtf8();
}

/// Why the server would refuse a text record's content (422 without a
/// field), so the app stops it before the reservation.
enum TextRefusal {
  /// Empty, or only whitespace after the BOM.
  blank,

  /// A speaker line names someone with more than [maxSpeakerName] characters.
  nameTooLong,

  /// More than [maxSpeakers] different speakers.
  tooManySpeakers,

  /// A KakaoTalk export header with no message under it.
  noMessages,
}

class TextRefused implements Exception {
  const TextRefused(this.reason);
  final TextRefusal reason;
  @override
  String toString() => 'TextRefused(${reason.name})';
}

// The rules below follow the server parser (#128 `backend/app/services/
// kakao.py` at 4c144b8) so the app and the server judge a file the same way.

/// A speaker name may have 1 to 100 characters (counted as Unicode code
/// points, like the server).
const maxSpeakerName = 100;

/// More different speakers than this is not a chat export.
const maxSpeakers = 2000;

// Android / PC export: `[이름] [오후 3:12] 내용`. A name may contain `]`
// (`[엄마 [회사]] [오후 3:12] …`): it ends at the first `] [오전|오후 시:분] `.
// `[\s\S]` is any character, like Python's `.` within a line (Dart's `.` also
// stops at U+2028 and U+2029).
final _bracket = RegExp(r'^\[([\s\S]+?)\] \[(?:오전|오후) \d{1,2}:\d{2}\] ');
// iOS / desktop export: `2025. 9. 20. 오후 3:12, 이름 : 내용` and variants.
final _dated = RegExp(
  r'^\d{4}(?:년 ?|[.\-/] ?)\d{1,2}(?:월 ?|[.\-/] ?)\d{1,2}(?:일|\.)?'
  r'(?: [가-힣]요일)? ?(?:(?:오전|오후) )?\d{1,2}:\d{2}(?::\d{2})?, ([\s\S]+?) : ',
);

// Export header: a line ending in `카카오톡 대화` (`… 님과 카카오톡 대화`) and a
// `저장한 날짜 : …` line, both within the first [_headerLines] lines. With it, a
// one-message export is a chat; without it, one timestamped line is not.
final _headerTitle = RegExp(r'^[\s\S]*카카오톡 대화\s*$');
final _headerSaved = RegExp(r'^저장한 날짜 : ');
const _headerLines = 5;
const _minMessages = 2;

/// Whitespace as the server's Python `str.strip()` sees it. Dart's `trim()`
/// differs slightly (it also removes U+FEFF and keeps U+001C–U+001F).
const _whitespace = {
  0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x1c, 0x1d, 0x1e, 0x1f, 0x20, 0x85, 0xa0, //
  0x1680, 0x2000, 0x2001, 0x2002, 0x2003, 0x2004, 0x2005, 0x2006, 0x2007,
  0x2008, 0x2009, 0x200a, 0x2028, 0x2029, 0x202f, 0x205f, 0x3000,
};

String _strip(String text) {
  final runes = text.runes.toList();
  var start = 0, end = runes.length;
  while (start < end && _whitespace.contains(runes[start])) {
    start++;
  }
  while (end > start && _whitespace.contains(runes[end - 1])) {
    end--;
  }
  return String.fromCharCodes(runes.sublist(start, end));
}

bool _blank(String text) => text.runes.every(_whitespace.contains);

/// Reads the file as a stream and judges it as the server will. Throws
/// [TextNotUtf8] for a byte that is not valid UTF-8, [TextRefused] for content
/// the server refuses, and the read error itself when the file cannot be read.
Future<TextAnalysis> analyzeTextRecord(RecordFile file) async {
  if (file.kind != RecordKind.text) return TextAnalysis.plain;
  // Insertion order is kept, so equal counts stay in first-seen order.
  final counts = <String, int>{};
  var total = 0;
  var index = 0;
  var headerTitle = false, headerSaved = false, hasText = false;
  final lines = const Utf8Decoder()
      .bind(file.openRead())
      .transform(const LineSplitter())
      .handleError(
        (Object _) => throw const TextNotUtf8(),
        test: (error) => error is FormatException,
      );
  await for (var line in lines) {
    if (index == 0 && line.startsWith('﻿')) line = line.substring(1);
    if (!hasText && !_blank(line)) hasText = true;
    if (index < _headerLines) {
      headerTitle = headerTitle || _headerTitle.hasMatch(line);
      headerSaved = headerSaved || _headerSaved.hasMatch(line);
    }
    index++;
    final match = _bracket.firstMatch(line) ?? _dated.firstMatch(line);
    final name = match == null ? '' : _strip(match.group(1)!);
    if (name.isEmpty) continue;
    // Cutting the name could merge two speakers, and skipping the line could
    // turn a chat into plain text and skip the speaker check: refuse instead.
    if (name.runes.length > maxSpeakerName) {
      throw const TextRefused(TextRefusal.nameTooLong);
    }
    if (!counts.containsKey(name) && counts.length >= maxSpeakers) {
      throw const TextRefused(TextRefusal.tooManySpeakers);
    }
    counts.update(name, (n) => n + 1, ifAbsent: () => 1);
    total++;
  }
  if (!hasText) throw const TextRefused(TextRefusal.blank);
  if (headerTitle && headerSaved) {
    if (total == 0) throw const TextRefused(TextRefusal.noMessages);
  } else if (total < _minMessages) {
    // A single stray timestamp is not a chat export.
    return TextAnalysis.plain;
  }
  final ordered = counts.entries.toList();
  final speakers = [
    for (final entry
        in [for (var i = 0; i < ordered.length; i++) (i, ordered[i])]
          ..sort((a, b) {
            final byCount = b.$2.value.compareTo(a.$2.value);
            return byCount != 0 ? byCount : a.$1.compareTo(b.$1);
          }))
      ChatSpeaker(entry.$2.key, entry.$2.value),
  ];
  return TextAnalysis(kakao: true, speakers: speakers, messages: total);
}

String formatCount(int value) {
  final digits = value.toString();
  final out = StringBuffer();
  for (var i = 0; i < digits.length; i++) {
    if (i > 0 && (digits.length - i) % 3 == 0) out.write(',');
    out.write(digits[i]);
  }
  return out.toString();
}
