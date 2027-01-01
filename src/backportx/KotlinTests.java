// Use the official embeddable Kotlin compiler's PSI. No project code is loaded here.
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Base64;
import java.util.HashSet;
import java.util.Set;
import org.jetbrains.kotlin.cli.common.CLIConfigurationKeys;
import org.jetbrains.kotlin.cli.common.messages.MessageCollector;
import org.jetbrains.kotlin.cli.jvm.compiler.EnvironmentConfigFiles;
import org.jetbrains.kotlin.cli.jvm.compiler.KotlinCoreEnvironment;
import org.jetbrains.kotlin.com.intellij.openapi.util.Disposer;
import org.jetbrains.kotlin.com.intellij.psi.PsiErrorElement;
import org.jetbrains.kotlin.com.intellij.psi.util.PsiTreeUtil;
import org.jetbrains.kotlin.config.CompilerConfiguration;
import org.jetbrains.kotlin.psi.*;

public class KotlinTests {
    static final Set<String> TYPES = Set.of("Test", "ParameterizedTest", "RepeatedTest",
                                           "TestFactory", "TestTemplate");
    static String encode(String text) {
        return Base64.getEncoder().encodeToString(text.getBytes(StandardCharsets.UTF_8));
    }
    static void scan(int file, KtClassOrObject cls, String owner, Set<String> annotations) {
        for (var member : cls.getDeclarations()) {
            if (member instanceof KtClassOrObject child) {
                scan(file, child, owner + "$" + child.getName(), annotations);
            }
            if (!(member instanceof KtNamedFunction fn)) continue;
            boolean test = fn.getAnnotationEntries().stream().anyMatch(a ->
                a.getShortName() != null && annotations.contains(a.getShortName().asString()));
            if (!test) continue;
            var range = fn.getTextRange();
            System.out.printf("TEST\t%d\t%s\t%s\t%d\t%d\t%d\t%s%n", file, encode(owner),
                encode(fn.getName()), range.getStartOffset(), range.getEndOffset(), cls.getBody().getRBrace().getTextOffset(), encode(fn.getText()));
        }
    }
    public static void main(String[] args) throws Exception {
        var disposable = Disposer.newDisposable();
        try {
            var cfg = new CompilerConfiguration();
            cfg.put(CLIConfigurationKeys.MESSAGE_COLLECTOR_KEY, MessageCollector.Companion.getNONE());
            var env = KotlinCoreEnvironment.createForProduction(disposable, cfg, EnvironmentConfigFiles.JVM_CONFIG_FILES);
            var factory = new KtPsiFactory(env.getProject(), false);
            for (int i = 0; i < args.length; i++) {
                Path path = Path.of(args[i]);
                String text = Files.readString(path).replace("\r\n", "\n").replace('\r','\n');
                KtFile file = factory.createFile(path.getFileName().toString(), text);
                if (PsiTreeUtil.findChildOfType(file, PsiErrorElement.class) != null)
                    throw new IllegalArgumentException("Kotlin syntax error: " + path);
                var annotations = new HashSet<>(TYPES);
                for (var imp : file.getImportDirectives()) {
                    if (imp.getAliasName() != null && imp.getImportedFqName() != null
                        && TYPES.contains(imp.getImportedFqName().shortName().asString()))
                        annotations.add(imp.getAliasName());
                }
                for (var decl : file.getDeclarations()) {
                    if (decl instanceof KtClassOrObject cls && cls.getFqName() != null)
                        scan(i, cls, cls.getFqName().asString(), annotations);
                    if (decl instanceof KtNamedFunction fn && fn.getAnnotationEntries().stream().anyMatch(
                            a -> a.getShortName() != null && annotations.contains(a.getShortName().asString())))
                        throw new IllegalArgumentException("Top-level test function needs review");
                }
            }
        } finally {
            Disposer.dispose(disposable);
        }
    }
}
