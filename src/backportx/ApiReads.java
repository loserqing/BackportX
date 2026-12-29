import java.io.*;
import java.nio.file.*;
import java.util.*;
import java.util.jar.JarFile;
import org.objectweb.asm.*;
import org.objectweb.asm.tree.*;

// Read class files as data. Never load or initialize application classes.
public class ApiReads implements Opcodes {
    static ClassNode read(byte[] bytes) {
        var c = new ClassNode();
        new ClassReader(bytes).accept(c, ClassReader.SKIP_DEBUG | ClassReader.SKIP_FRAMES);
        return c;
    }
    static ClassNode find(Path dir, String owner) throws IOException {
        var p = dir.resolve(owner + ".class").normalize();
        if (!p.startsWith(dir) || !Files.isRegularFile(p)) return null;
        var c = read(Files.readAllBytes(p));
        return owner.equals(c.name) ? c : null;
    }
    static MethodNode method(ClassNode c, String name, String desc) {
        for (var m : c.methods) if (m.name.equals(name) && m.desc.equals(desc)) return m;
        return null;
    }
    // Restrict comparison to straight-line stack operations with fully symbolic operands.
    static List<String> code(MethodNode m) {
        List<String> result = new ArrayList<>();
        if (m == null || !m.tryCatchBlocks.isEmpty() ||
            (m.access & (ACC_SYNCHRONIZED | ACC_STATIC | ACC_BRIDGE | ACC_SYNTHETIC)) != 0)
            return result;
        for (var n : m.instructions) {
            int op = n.getOpcode();
            if (op < 0) continue;
            if (n instanceof VarInsnNode v && op == ALOAD && v.var == 0) result.add("this");
            else if (n instanceof FieldInsnNode f && op == GETFIELD)
                result.add("field " + f.owner + "." + f.name + ":" + f.desc);
            else if (n instanceof MethodInsnNode a)
                result.add(op + " " + a.owner + "." + a.name + a.desc + " " + a.itf);
            else if (n instanceof TypeInsnNode t && op == CHECKCAST) result.add("cast " + t.desc);
            else if (op >= IRETURN && op <= ARETURN) result.add("return " + op);
            else return List.of();
        }
        return result;
    }
    static boolean extracted(ClassNode up, MethodNode api, MethodNode prior, List<String> path) {
        var now = method(up, prior.name, prior.desc);
        var after = code(now);
        if (after.isEmpty()) return false;
        var invoke = INVOKEVIRTUAL + " " + up.name + "." + api.name + api.desc + " false";
        if (Collections.frequency(after, invoke) != 1) return false;
        int pos = after.indexOf(invoke);
        if (pos != 1 || !after.get(0).equals("this")) return false;
        var expanded = new ArrayList<>(path.subList(0, path.size()-1));
        expanded.addAll(after.subList(pos+1, after.size()));
        return expanded.equals(code(prior));
    }
    static String match(ClassNode up, MethodNode api, ClassNode old) {
        if (old == null || !up.name.equals(old.name)) return "NO_OLD_OWNER";
        if (method(old, api.name, api.desc) != null) return "ALREADY_PRESENT";
        var path = code(api);
        if (!api.desc.startsWith("()") || path.size() < 3 || !path.get(0).equals("this") ||
            !path.get(1).startsWith("field " + up.name + ".") ||
            !path.get(path.size()-1).startsWith("return ")) return "UNSUPPORTED_BEHAVIOR";
        var field = up.fields.stream().filter(f -> path.get(1).equals(
            "field " + up.name + "." + f.name + ":" + f.desc)).findFirst().orElseThrow();
        var prior = old.fields.stream().filter(f -> f.name.equals(field.name)).findFirst();
        if (prior.isEmpty()) return "MISSING_STATE\t" + field.name;
        var f = prior.get();
        if (f.access != field.access || (f.access & (ACC_PRIVATE|ACC_FINAL|ACC_STATIC)) !=
            (ACC_PRIVATE|ACC_FINAL) || !field.desc.equals(f.desc) || !Objects.equals(field.signature,f.signature))
            return "FIELD_DRIFT\t" + field.name;
        boolean direct = path.size() == 3;
        if (!direct && !((path.size()==4 || path.size()==5 && path.get(3).startsWith("cast ")) &&
            (path.get(2).startsWith(INVOKEVIRTUAL+" ") || path.get(2).startsWith(INVOKEINTERFACE+" ")) &&
            path.get(2).contains("()"))) return "UNSUPPORTED_BEHAVIOR";
        var matches = new ArrayList<String>();
        for (var m : old.methods) {
            if (direct ? m.desc.equals(api.desc) && path.equals(code(m)) : extracted(up,api,m,path))
                matches.add(m.name + m.desc);
        }
        if (matches.size()!=1) return matches.isEmpty() ? "NO_MATCH" : "AMBIGUOUS";
        return (direct ? "SAME_READ" : "EXTRACTED_READ")+"\t"+field.name+"\t"+matches.get(0);
    }
    record Site(String owner, String name, String desc) {}
    public static void main(String[] args) throws Exception {
        var up = Path.of(args[0]);
        var rebuilt = Path.of(args[2]);
        var current = Path.of(args[3]);
        var requested = Set.of(args[4].split(","));
        var sites = new LinkedHashSet<Site>();
        for (int i=6; i<args.length; i++) try (var files=Files.walk(Path.of(args[i]))) {
            for (var file : files.filter(p->p.toString().endsWith(".class")).sorted().toList())
                for (var m : read(Files.readAllBytes(file)).methods)
                    for (var n : m.instructions)
                        if (n instanceof MethodInsnNode a && requested.contains(a.name))
                            sites.add(new Site(a.owner,a.name,a.desc));
        }
        try (var jar=new JarFile(args[1])) {
            for (var s : sites) {
                var c=find(up,s.owner);
                if (c==null || c.name.contains("$")) continue;
                var m=method(c,s.name,s.desc);
                if (m==null) continue;
                var entry=jar.getJarEntry(s.owner+".class");
                if (entry==null) continue;
                ClassNode old;
                try (var in=jar.getInputStream(entry)) { old=read(in.readAllBytes()); }
                var cur=find(current,s.owner);
                var status=match(c,m,old);
                if (!status.equals(match(c,m,find(rebuilt,s.owner))) ||
                    cur!=null && !status.equals(match(c,m,cur))) status="ENVIRONMENT_DRIFT";
                if (!args[5].equals("-")) {
                    var compiled=find(Path.of(args[5]),s.owner);
                    var test=compiled==null ? null : method(compiled,s.name,s.desc);
                    if (test==null || m.access!=test.access || code(m).isEmpty() || !code(m).equals(code(test)))
                        status="BYTECODE_MISMATCH";
                }
                System.out.println(String.join("\t","API",s.owner,s.name,s.desc,status));
            }
        }
    }
}
