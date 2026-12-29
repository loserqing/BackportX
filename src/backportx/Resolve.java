
import java.util.*;
import org.apache.maven.repository.internal.MavenRepositorySystemUtils;
import org.eclipse.aether.*;
import org.eclipse.aether.artifact.DefaultArtifact;
import org.eclipse.aether.collection.*;
import org.eclipse.aether.connector.basic.BasicRepositoryConnectorFactory;
import org.eclipse.aether.graph.Dependency;
import org.eclipse.aether.repository.*;
import org.eclipse.aether.resolution.*;
import org.eclipse.aether.spi.connector.RepositoryConnectorFactory;
import org.eclipse.aether.spi.connector.transport.TransporterFactory;
import org.eclipse.aether.transport.http.HttpTransporterFactory;
import org.eclipse.aether.util.filter.DependencyFilterUtils;
public class Resolve {
 public static void main(String[] args) throws Exception {
  var locator=MavenRepositorySystemUtils.newServiceLocator();
  locator.addService(RepositoryConnectorFactory.class,BasicRepositoryConnectorFactory.class);
  locator.addService(TransporterFactory.class,HttpTransporterFactory.class);
  var repo=locator.getService(RepositorySystem.class);
  var session=MavenRepositorySystemUtils.newSession();
  session.setLocalRepositoryManager(repo.newLocalRepositoryManager(session,new LocalRepository(args[0])));
  session.setIgnoreArtifactDescriptorRepositories(true);
  session.setChecksumPolicy(RepositoryPolicy.CHECKSUM_POLICY_FAIL);
  session.setArtifactDescriptorPolicy(new org.eclipse.aether.util.repository.SimpleArtifactDescriptorPolicy(false,false));
  for(String key:List.of("java.version","java.home","os.name","os.arch","os.version"))session.setSystemProperty(key,System.getProperty(key));
  session.setOffline(Boolean.getBoolean("offline"));
  var request=new CollectRequest();
  request.addRepository(new RemoteRepository.Builder("central","default","https://repo.maven.apache.org/maven2").build());
  for(String gav:Arrays.copyOfRange(args,1,args.length))request.addDependency(new Dependency(new DefaultArtifact(gav),"runtime"));
  var result=repo.resolveDependencies(session,new DependencyRequest(request,DependencyFilterUtils.classpathFilter("runtime")));
  for(var item:result.getArtifactResults())System.out.println("ARTIFACT\t"+item.getArtifact()+"\t"+item.getArtifact().getFile());
 }
}
