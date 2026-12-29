import com.sun.source.tree.*;
import com.sun.source.util.*;
import java.nio.file.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import javax.lang.model.element.*;
import javax.tools.*;
import javax.lang.model.type.*;
import java.util.stream.Collectors;

// Join javac's UTF-16 source coordinates to Tree-sitter's UTF-8 byte offsets.
public class Calls extends TreePathScanner<Void, Void> {
    boolean fixtures;
    final Trees trees;
    final JavacTask task;
    final Path root;
    final Map<CompilationUnitTree, int[]> sources = new HashMap<>();
    Calls(JavacTask task, Path root) {
        this.task = task;
        trees = Trees.instance(task);
        this.root = root;
    }
    static int[] byteOffsets(CharSequence source) {
        int[] offsets=new int[source.length()+1];
        int bytes=0;
        for (int i=0; i<source.length();) {
            int cp=Character.codePointAt(source,i);
            bytes+=cp<128 ? 1 : cp<2048 ? 2 : cp<65536 ? 3 : 4;
            i+=Character.charCount(cp);
            offsets[i]=bytes;
        }
        return offsets;
    }
    String position(TreePath path) {
        if (path == null) return "-";
        var unit = path.getCompilationUnit();
        long offset = trees.getSourcePositions().getStartPosition(unit, path.getLeaf());
        if (offset < 0) return "-";
        int[] bytes = sources.get(unit);
        if (bytes == null) return "-";
        var file = root.relativize(Path.of(unit.getSourceFile().toUri())).toString().replace('\\', '/');
        return file + ":" + bytes[(int) offset];
    }
    // Keep the probe runnable on JDK 11, including its --release 6 compiler.
    String descriptor(TypeMirror type) {
        var erased = task.getTypes().erasure(type);
        switch (erased.getKind()) {
            case ARRAY: return "[" + descriptor(((ArrayType) erased).getComponentType());
            case DECLARED:
                var element = (TypeElement) ((DeclaredType) erased).asElement();
                return "L" + task.getElements().getBinaryName(element).toString().replace('.', '/') + ";";
            case VOID: return "V";
            case INT: return "I";
            case LONG: return "J";
            case BOOLEAN: return "Z";
            case DOUBLE: return "D";
            case FLOAT: return "F";
            case CHAR: return "C";
            case SHORT: return "S";
            case BYTE: return "B";
            default: throw new IllegalArgumentException("Unsupported signature");
        }
    }
    public Void visitMethod(MethodTree node, Void p) {
        var path=getCurrentPath();
        var symbol = trees.getElement(path);
        if (symbol instanceof ExecutableElement) {
            var e = (ExecutableElement) symbol;
            boolean ctor = e.getKind() == ElementKind.CONSTRUCTOR;
            // Do not guess JVM synthetic parameters of local, inner or enum constructors.
            if (ctor && !(e.getEnclosingElement() instanceof TypeElement)) return super.visitMethod(node,p);
            var t = ctor ? (TypeElement) e.getEnclosingElement() : null;
            if (ctor && (
                    t.getKind() != ElementKind.CLASS ||
                    !(t.getNestingKind() == NestingKind.TOP_LEVEL ||
                      t.getNestingKind() == NestingKind.MEMBER && t.getModifiers().contains(Modifier.STATIC)))) {
                return super.visitMethod(node,p);
            }
            if (!ctor && e.getKind()!=ElementKind.METHOD) return super.visitMethod(node,p);
            var args=e.getParameters().stream().map(a->descriptor(a.asType())).collect(Collectors.joining());
            var desc="("+args+")"+descriptor(e.getReturnType());
            System.out.println((ctor ? "CTOR\t" : "METHOD\t")+position(path)+"\t"+desc);
        }
        return super.visitMethod(node,p);
    }
    void record() {
        var path = getCurrentPath();
        var symbol = trees.getElement(path);
        if (!(symbol instanceof ExecutableElement)) return;
        var e = (ExecutableElement) symbol;
        var location = position(path);
        if (!location.equals("-")) {
            // The end offset distinguishes nested calls that share a receiver.
            long end = trees.getSourcePositions().getEndPosition(path.getCompilationUnit(),path.getLeaf());
            if (end < 0) return;
            int endBytes = sources.get(path.getCompilationUnit())[(int)end];
            System.out.println("CALL\t"+location+":"+endBytes+"\t"+position(trees.getPath(e))+"\t"+e.getEnclosingElement()+"#"+e);
        }
    }
    // Keep ordinary production reports unchanged. Test fixtures also depend on
    // references such as Helper::normalize and compile-time constants.
    void field() {
        if (!fixtures) return;
        var path=getCurrentPath();
        var symbol = trees.getElement(path);
        if (!(symbol instanceof VariableElement) || symbol.getKind()!=ElementKind.FIELD) return;
        var e = (VariableElement) symbol;
        var location=position(path);
        long end=trees.getSourcePositions().getEndPosition(path.getCompilationUnit(),path.getLeaf());
        if (end<0 || location.equals("-")) return;
        String owner=task.getElements().getBinaryName((TypeElement)e.getEnclosingElement()).toString();
        int stop=sources.get(path.getCompilationUnit())[(int)end];
        System.out.println("FIELD\t"+location+":"+stop+"\t"+owner+"#"+e.getSimpleName()+"\t"+e.asType());
    }
    public Void visitMemberReference(MemberReferenceTree n, Void p) {
        if (fixtures) record();
        return super.visitMemberReference(n,p);
    }
    public Void visitIdentifier(IdentifierTree n, Void p) { field(); return super.visitIdentifier(n,p); }
    public Void visitMemberSelect(MemberSelectTree n, Void p) { field(); return super.visitMemberSelect(n,p); }
    public Void visitMethodInvocation(MethodInvocationTree n, Void p) { record(); return super.visitMethodInvocation(n,p); }
    public Void visitNewClass(NewClassTree n, Void p) { record(); return super.visitNewClass(n,p); }

    public static void main(String[] args) throws Exception {
        var compiler = ToolProvider.getSystemJavaCompiler();
        var diagnostics = new DiagnosticCollector<JavaFileObject>();
        var root = Path.of(args[2]);
        try (var files=compiler.getStandardFileManager(diagnostics,Locale.ROOT,StandardCharsets.UTF_8);
             var paths=Files.walk(root)) {
            var inputs=files.getJavaFileObjectsFromPaths(paths.filter(p->p.toString().endsWith(".java")).sorted().collect(Collectors.toList()));
            var task=(JavacTask)compiler.getTask(null,files,diagnostics,
                List.of("-proc:none","--release",args[0],"-classpath",args[1],"-sourcepath",args.length>3 ? args[3] : ""),null,inputs);
            var units=task.parse();
            task.analyze();
            boolean failed=false;
            for (var d:diagnostics.getDiagnostics()) if(d.getKind()==Diagnostic.Kind.ERROR) {
                failed=true;
                System.out.println("ERROR\t"+d.getSource()+":"+d.getLineNumber()+"\t"+d.getCode()+"\t"+d.getMessage(Locale.ROOT).replace('\n',' '));
            }
            if(failed) return;
            var scanner=new Calls(task,root);
            scanner.fixtures=args.length>3;
            for(var unit:units) scanner.sources.put(unit,byteOffsets(unit.getSourceFile().getCharContent(true)));
            for(var unit:units) scanner.scan(unit,null);
            System.out.println("OK");
        }
    }
}
