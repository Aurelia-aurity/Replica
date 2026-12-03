import 'dart:io';
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/auth/preview_auth_service.dart';
import 'package:mobile/main.dart';
import 'package:mobile/services/backend_service.dart';
import 'package:mobile/settings/consent_history.dart';
import 'package:mobile/settings/settings_screen.dart';

/// Answers every page with [answer]: a page, or an error to throw.
class _FixedConsents implements ConsentHistoryService {
  const _FixedConsents(this.answer);
  final Object answer;

  @override
  Future<ConsentHistoryPage> page({required int offset}) async {
    if (answer is ConsentHistoryPage) return answer as ConsentHistoryPage;
    throw answer;
  }
}

/// Renders the SC-12 record consent sheet at 390x844 for the docs, with
/// synthetic records and the app's own theme (read from `ReplicaApp`).
///
/// The states are checked in every test run. Images are written to
/// `docs/screenshots/issue103/` only with `--dart-define=SC12_CAPTURES=true`,
/// which loads Malgun Gothic (as the default Roboto family) and the Material
/// Icons font from the Windows paths below.
void main() {
  const capture = bool.fromEnvironment('SC12_CAPTURES');
  final boundary = GlobalKey();

  setUpAll(() async {
    if (!capture) return;
    final text = await File('C:/Windows/Fonts/malgun.ttf').readAsBytes();
    await (FontLoader(
      'Roboto',
    )..addFont(Future.value(ByteData.sublistView(text)))).load();
    final icons = await File(
      'C:/flutter/bin/cache/artifacts/material_fonts/MaterialIcons-Regular.otf',
    ).readAsBytes();
    await (FontLoader(
      'MaterialIcons',
    )..addFont(Future.value(ByteData.sublistView(icons)))).load();
  });

  Future<void> show(WidgetTester tester, ConsentHistoryService service) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(390, 844);
    addTearDown(tester.view.resetDevicePixelRatio);
    addTearDown(tester.view.resetPhysicalSize);
    final auth = PreviewAuthService();
    addTearDown(auth.dispose);
    await tester.pumpWidget(ReplicaApp(authService: auth));
    final theme = tester.widget<MaterialApp>(find.byType(MaterialApp)).theme;
    await tester.pumpWidget(
      RepaintBoundary(
        key: boundary,
        child: MaterialApp(
          debugShowCheckedModeBanner: false,
          theme: theme,
          home: SettingsScreen(
            isDemo: true,
            accountEmail: 'synthetic@example.com',
            consentHistory: service,
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('기록 사용 동의 내역'));
    await tester.pumpAndSettle();
    // Scroll the sheet so the record list starts at its top.
    await tester.runAsync(
      () => Scrollable.ensureVisible(
        tester.element(find.text('기록별 동의')),
        alignment: 0,
      ),
    );
    await tester.pumpAndSettle();
  }

  Future<void> save(WidgetTester tester, String name) async {
    expect(tester.takeException(), isNull);
    if (!capture) return;
    final render =
        boundary.currentContext!.findRenderObject()! as RenderRepaintBoundary;
    await tester.runAsync(() async {
      final image = await render.toImage(pixelRatio: 2);
      final data = await image.toByteData(format: ui.ImageByteFormat.png);
      final output = File('docs/screenshots/issue103/$name.png');
      await output.parent.create(recursive: true);
      await output.writeAsBytes(data!.buffer.asUint8List());
      image.dispose();
    });
  }

  testWidgets('capture: record consents with missing information and more', (
    tester,
  ) async {
    await show(
      tester,
      _FixedConsents(
        ConsentHistoryPage(
          items: [
            ConsentRecord(
              id: 'r1',
              name: '엄마와의 카카오톡 대화.txt',
              createdAt: DateTime(2026, 11, 28, 21, 4),
              consentAt: DateTime(2026, 11, 28, 21, 4),
            ),
            ConsentRecord(
              id: 'r2',
              name: '통화 녹음 2024-03-12.m4a',
              createdAt: DateTime(2026, 11, 20, 9, 31),
              consentAt: DateTime(2026, 11, 20, 9, 31),
            ),
            ConsentRecord(
              id: 'r3',
              name: '예전에 올린 일기.txt',
              createdAt: DateTime(2026, 10, 2, 13, 15),
            ),
          ],
          nextOffset: 50,
        ),
      ),
    );
    expect(find.text('동의 정보 미제공'), findsOneWidget);
    expect(find.text('더 불러오기'), findsOneWidget);
    await save(tester, 'sc12-consents');
  });

  testWidgets('capture: no records yet', (tester) async {
    await show(tester, const _FixedConsents(ConsentHistoryPage(items: [])));
    expect(find.text('아직 올린 기록이 없어요'), findsOneWidget);
    await save(tester, 'sc12-consents-empty');
  });

  testWidgets('capture: the list could not be loaded', (tester) async {
    await show(
      tester,
      const _FixedConsents(
        BackendFailure(BackendFailureKind.network, retryable: true),
      ),
    );
    expect(find.text('동의 내역을 불러오지 못했어요'), findsOneWidget);
    await save(tester, 'sc12-consents-failed');
  });
}
