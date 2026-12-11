import 'package:flutter/material.dart';

import '../shared/conversation_widgets.dart';
import 'record_controller.dart';
import 'record_models.dart';
import 'record_picker.dart';
import 'speaker_choice.dart';
import 'text_analysis.dart';

class RecordUploadScreen extends StatefulWidget {
  const RecordUploadScreen({
    super.key,
    required this.controller,
    required this.picker,
  });
  final RecordController controller;
  final RecordPicker picker;
  @override
  State<RecordUploadScreen> createState() => _RecordUploadScreenState();
}

class _RecordUploadScreenState extends State<RecordUploadScreen> {
  bool _picking = false;
  String? _pickerError;
  late RecordKind _kind;
  @override
  void initState() {
    super.initState();
    _kind = widget.controller.selected?.kind ?? RecordKind.text;
  }

  Future<void> _pick() async {
    if (_picking) return;
    setState(() {
      _picking = true;
      _pickerError = null;
    });
    try {
      final file = await (widget.picker == pickRecordFile
          ? pickRecordFile(kind: _kind)
          : widget.picker());
      if (!mounted || file == null) return;
      if (widget.controller.service.policy.validate(file) == null &&
          file.kind != _kind) {
        setState(
          () => _pickerError = _kind == RecordKind.text
              ? '텍스트 기록은 .txt 파일을 선택해 주세요.'
              : '음성 기록은 .wav, .mp3, .m4a 파일을 선택해 주세요.',
        );
        return;
      }
      widget.controller.select(file);
    } catch (_) {
      if (mounted) setState(() => _pickerError = '파일을 열지 못했어요. 다시 선택해 주세요.');
    } finally {
      if (mounted) setState(() => _picking = false);
    }
  }

  void _changeKind(RecordKind kind) {
    if (_kind == kind) return;
    widget.controller.beginSelection();
    setState(() {
      _kind = kind;
      _pickerError = null;
    });
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: widget.controller,
    builder: (context, _) {
      final c = widget.controller;
      final file = c.selected;
      final busy = c.uploading;
      final locked = c.attempt != null;
      // Once the server takes no audio (`AUDIO_RECORD_UNAVAILABLE`), the
      // screen moves to text, where its notice sends the user. An audio
      // attempt still waiting for '새 파일로 시작' keeps it until then.
      if (c.audioUnavailable && _kind == RecordKind.audio && !locked) {
        _kind = RecordKind.text;
      }
      final editable = !busy && !locked && !_picking;
      final analysis = c.analysis;
      return PopScope(
        canPop: !busy,
        onPopInvokedWithResult: (didPop, _) {
          if (didPop) c.leaveUpload();
        },
        child: Scaffold(
          backgroundColor: replicaBackground,
          appBar: AppBar(
            backgroundColor: replicaBackground,
            surfaceTintColor: Colors.transparent,
            titleSpacing: 0,
            title: const Text(
              '기록 올리기',
              style: TextStyle(fontSize: 20, fontWeight: FontWeight.w700),
            ),
            automaticallyImplyLeading: false,
            leading: busy
                ? null
                : BackButton(onPressed: () => Navigator.of(context).pop()),
          ),
          body: SafeArea(
            bottom: false,
            child: Center(
              child: ConstrainedBox(
                constraints: const BoxConstraints(maxWidth: 640),
                child: ListView(
                  padding: const EdgeInsets.fromLTRB(20, 20, 20, 24),
                  children: [
                    const Text(
                      '어떤 기록인가요?',
                      style: TextStyle(
                        fontWeight: FontWeight.w600,
                        color: Color(0xFF4C5C54),
                      ),
                    ),
                    const SizedBox(height: 14),
                    IntrinsicHeight(
                      child: Row(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          Expanded(child: _kindCard(RecordKind.text, editable)),
                          const SizedBox(width: 12),
                          Expanded(
                            child: _kindCard(
                              RecordKind.audio,
                              editable && !c.audioUnavailable,
                              unavailable: c.audioUnavailable,
                            ),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 22),
                    Container(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 16,
                        vertical: 14,
                      ),
                      decoration: _card(),
                      child: Row(
                        children: [
                          Container(
                            padding: const EdgeInsets.all(12),
                            decoration: BoxDecoration(
                              color: const Color(0xFFE2EEE9),
                              borderRadius: BorderRadius.circular(14),
                            ),
                            child: Icon(
                              _kind == RecordKind.text
                                  ? Icons.insert_drive_file_outlined
                                  : Icons.graphic_eq,
                              color: replicaGreen,
                            ),
                          ),
                          const SizedBox(width: 12),
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  file?.name ?? '파일을 선택해 주세요',
                                  maxLines: 2,
                                  overflow: TextOverflow.ellipsis,
                                  style: const TextStyle(
                                    fontWeight: FontWeight.w600,
                                    fontSize: 15,
                                  ),
                                ),
                                const SizedBox(height: 5),
                                Text(
                                  file == null
                                      ? (_kind == RecordKind.text
                                            ? '.txt'
                                            : '.wav .mp3 .m4a')
                                      : '${formatBytes(file.sizeBytes)} · ${file.kind == RecordKind.text ? (analysis?.label ?? '텍스트 파일') : '음성 파일'}',
                                  style: _muted,
                                ),
                              ],
                            ),
                          ),
                          TextButton(
                            onPressed: editable ? _pick : null,
                            style: TextButton.styleFrom(
                              minimumSize: const Size(48, 44),
                              padding: const EdgeInsets.symmetric(
                                horizontal: 8,
                              ),
                            ),
                            child: Text(
                              _picking
                                  ? '선택 중'
                                  : file == null
                                  ? '파일 선택'
                                  : '변경',
                              style: const TextStyle(
                                decoration: TextDecoration.underline,
                              ),
                            ),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 8),
                    Text(
                      '최대 ${formatBytes(c.service.policy.maxBytes)}${c.service.isPreview ? ' · 미리보기 기준' : ''}',
                      style: _muted,
                    ),
                    if (_pickerError != null || c.selectionError != null)
                      Padding(
                        padding: const EdgeInsets.only(top: 10),
                        child: Text(
                          _pickerError ?? c.selectionError!,
                          style: const TextStyle(color: Color(0xFFB3261E)),
                        ),
                      ),
                    if (c.analyzing)
                      const Padding(
                        padding: EdgeInsets.only(top: 14),
                        child: Row(
                          children: [
                            SizedBox(
                              width: 16,
                              height: 16,
                              child: CircularProgressIndicator(strokeWidth: 2),
                            ),
                            SizedBox(width: 10),
                            Text('파일을 확인하는 중…', style: _muted),
                          ],
                        ),
                      ),
                    if (c.analysisError != null)
                      Padding(
                        padding: const EdgeInsets.only(top: 10),
                        child: Semantics(
                          liveRegion: true,
                          child: Text(
                            c.analysisError!,
                            key: const ValueKey('record-text-unreadable'),
                            style: const TextStyle(color: Color(0xFFB3261E)),
                          ),
                        ),
                      ),
                    if (_kind == RecordKind.text) ...[
                      if (c.needsSpeakers) ..._speakerSections(c, analysis!),
                      const SizedBox(height: 10),
                      const Text(
                        '공유·처리 권한이 있는 자료만 선택하고, 다른 사람의 개인정보는 올리기 전에 가려 주세요.',
                        style: _muted,
                      ),
                    ],
                    const SizedBox(height: 24),
                    Material(
                      color: const Color(0xFFE2EEE9),
                      borderRadius: BorderRadius.circular(16),
                      child: CheckboxListTile(
                        key: const ValueKey('record-consent'),
                        contentPadding: const EdgeInsets.symmetric(
                          horizontal: 10,
                          vertical: 8,
                        ),
                        controlAffinity: ListTileControlAffinity.leading,
                        activeColor: replicaGreen,
                        value: c.consent,
                        onChanged: busy || locked
                            ? null
                            : (value) => c.setConsent(value ?? false),
                        title: const Text(
                          '이 기록을 올릴 권한이 있고, 대화 상대의 말투 분석과 응답 생성에 쓰는 데 동의해요.',
                          style: TextStyle(fontSize: 14, height: 1.6),
                        ),
                      ),
                    ),
                    const SizedBox(height: 10),
                    const Text(
                      '확정된 기록만 개인화에 사용하며, 모델 학습에는 사용하지 않아요.',
                      style: _muted,
                    ),
                    if (c.service.isPreview)
                      const Padding(
                        padding: EdgeInsets.only(top: 12),
                        child: Text(
                          '미리보기 · 파일은 서버로 전송하지 않으며, 진행률은 합성 값이고 목록은 로그아웃하면 초기화돼요.',
                          style: _muted,
                        ),
                      ),
                    if (busy) ..._progress(c),
                    if (c.uploadNotice != null && !busy)
                      Padding(
                        padding: const EdgeInsets.only(top: 16),
                        child: Semantics(
                          liveRegion: true,
                          child: Text(
                            c.uploadNotice!,
                            style: const TextStyle(color: Color(0xFF3F5A4E)),
                          ),
                        ),
                      ),
                    if (c.uploadError != null)
                      Padding(
                        padding: const EdgeInsets.only(top: 16),
                        child: Semantics(
                          liveRegion: true,
                          child: Text(
                            c.uploadError!,
                            style: const TextStyle(color: Color(0xFFB3261E)),
                          ),
                        ),
                      ),
                    if (c.speakerConflictMessage case final conflict?)
                      Padding(
                        padding: const EdgeInsets.only(top: 16),
                        child: Semantics(
                          liveRegion: true,
                          child: Text(
                            conflict,
                            key: const ValueKey('record-speaker-conflict'),
                            style: const TextStyle(
                              color: aiAmber,
                              fontWeight: FontWeight.w700,
                            ),
                          ),
                        ),
                      )
                    else if (c.uploadSucceeded)
                      Padding(
                        padding: EdgeInsets.only(top: 16),
                        child: Text(
                          _kind == RecordKind.text
                              ? '기록을 저장했어요. 반영 상태는 목록에서 확인해 주세요.'
                              : '기록을 저장했어요. 전사 상태는 목록에서 확인해 주세요.',
                          style: const TextStyle(
                            color: replicaGreen,
                            fontWeight: FontWeight.w700,
                          ),
                        ),
                      ),
                    if (locked && !busy && !c.uploadSucceeded)
                      TextButton(
                        onPressed: c.beginSelection,
                        child: const Text('새 파일로 시작'),
                      ),
                  ],
                ),
              ),
            ),
          ),
          bottomNavigationBar: SafeArea(
            top: false,
            child: Center(
              heightFactor: 1,
              child: ConstrainedBox(
                constraints: const BoxConstraints(maxWidth: 640),
                child: Padding(
                  padding: const EdgeInsets.fromLTRB(20, 10, 20, 8),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      FilledButton(
                        key: const ValueKey('record-upload'),
                        style: FilledButton.styleFrom(
                          backgroundColor: replicaGreen,
                          minimumSize: const Size.fromHeight(56),
                        ),
                        onPressed: c.uploadSucceeded
                            ? () => Navigator.of(context).pop()
                            : c.canUpload
                            ? c.send
                            : null,
                        child: Text(
                          c.uploadSucceeded
                              ? '기록 목록 보기'
                              : busy
                              ? (_kind == RecordKind.text ? '반영 중' : '전사 중')
                              : c.speakerRecovery
                              ? '선택한 화자로 이어서 올리기'
                              : c.uploadError != null
                              ? '다시 시도'
                              : '올리기',
                          style: const TextStyle(
                            fontSize: 17,
                            fontWeight: FontWeight.w600,
                          ),
                        ),
                      ),
                      if (!busy && !c.uploadSucceeded)
                        TextButton(
                          onPressed: () => Navigator.of(context).pop(),
                          child: const Text('취소하고 돌아가기'),
                        ),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ),
      );
    },
  );

  List<Widget> _progress(RecordController c) {
    final upload = c.attempt;
    final transferring = upload?.stage == UploadStage.transfer;
    final percent = ((upload?.progress ?? 0) * 100).floor();
    return [
      Text(
        _kind == RecordKind.text ? '반영 중' : '전사 중',
        key: const ValueKey('record-upload-status'),
        style: const TextStyle(fontWeight: FontWeight.w600),
      ),
      const SizedBox(height: 20),
      LinearProgressIndicator(
        key: const ValueKey('record-upload-progress'),
        color: replicaGreen,
        value: transferring ? upload?.progress : null,
      ),
      const SizedBox(height: 10),
      Semantics(
        liveRegion: true,
        child: Text(
          c.cancelling
              ? '업로드를 취소하는 중…'
              : switch (upload?.stage) {
                  UploadStage.reserve => '업로드 준비 중…',
                  UploadStage.transfer =>
                    '파일 올리는 중 · $percent% (${formatBytes(upload!.bytesSent)} / ${formatBytes(upload.file.sizeBytes)})',
                  _ => '업로드 결과 확인 중…',
                },
        ),
      ),
      if (c.canCancelUpload || c.cancelling)
        Align(
          alignment: Alignment.centerLeft,
          child: TextButton(
            key: const ValueKey('record-upload-cancel'),
            onPressed: c.canCancelUpload ? c.cancelUpload : null,
            child: Text(c.cancelling ? '취소하는 중…' : '업로드 취소'),
          ),
        ),
    ];
  }

  List<Widget> _speakerSections(RecordController c, TextAnalysis analysis) =>
      speakerChoiceSections(
        speakers: analysis.speakers,
        target: c.targetSpeaker,
        provider: c.providerSpeaker,
        locked: c.uploading || (c.attempt != null && !c.speakerRecovery),
        // Speakers chosen again for the server are sent either way.
        sendSelection:
            c.service.policy.sendSpeakerSelection || c.speakerRecovery,
        onTarget: c.selectTarget,
        onProvider: c.selectProvider,
      );

  static const _muted = TextStyle(
    fontSize: 12,
    height: 1.6,
    color: Color(0xFF75817B),
  );
  BoxDecoration _card() => BoxDecoration(
    color: Colors.white,
    border: Border.all(color: replicaBorder),
    borderRadius: BorderRadius.circular(16),
  );

  /// [unavailable]: the server takes no records of this kind, said on the card
  /// instead of its file types.
  Widget _kindCard(RecordKind kind, bool enabled, {bool unavailable = false}) {
    final selected = kind == _kind;
    final audio = kind == RecordKind.audio;
    return Semantics(
      selected: selected,
      button: true,
      child: Material(
        color: selected ? const Color(0xFFF0F7F3) : Colors.white,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(16),
          side: BorderSide(
            color: selected ? replicaGreen : replicaBorder,
            width: selected ? 2 : 1,
          ),
        ),
        clipBehavior: Clip.antiAlias,
        child: InkWell(
          onTap: enabled ? () => _changeKind(kind) : null,
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Icon(
                  audio ? Icons.graphic_eq : Icons.description_outlined,
                  color: unavailable
                      ? const Color(0xFF9AA59F)
                      : audio
                      ? aiAmber
                      : replicaGreen,
                ),
                const SizedBox(height: 12),
                Text(
                  audio ? '음성' : '텍스트',
                  style: const TextStyle(
                    fontWeight: FontWeight.w700,
                    fontSize: 18,
                  ),
                ),
                const SizedBox(height: 10),
                Text(
                  unavailable
                      ? '지금은 올릴 수 없어요'
                      : audio
                      ? '.wav .mp3 .m4a'
                      : '카카오톡 내보내기, 일기 · .txt',
                  style: _muted,
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
